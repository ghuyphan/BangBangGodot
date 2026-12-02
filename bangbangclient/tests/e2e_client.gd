extends SceneTree

var main_node: Control = null
var client: Node = null
var failures: Array[String] = []
var shot_index: int = 0
var shot_dir: String = ""

func _log(msg: String) -> void:
	print("[E2E] ", msg)

func _fail(msg: String) -> void:
	push_error("[E2E FAIL] " + msg)
	failures.append(msg)

func _assert(cond: bool, msg: String) -> void:
	if not cond:
		_fail(msg)

func _wait_frames(n: int = 3) -> void:
	for _i in n:
		await process_frame

func _wait_sec(sec: float) -> void:
	await create_timer(sec).timeout

func _shot(name: String) -> void:
	if shot_dir.is_empty():
		return
	await _wait_frames(4)
	await RenderingServer.frame_post_draw
	var img := root.get_texture().get_image()
	if img == null or img.is_empty():
		_fail("Empty screenshot for " + name)
		return
	shot_index += 1
	var fname := "%s/%02d_%s.png" % [shot_dir, shot_index, name]
	var err := img.save_png(fname)
	if err != OK:
		_fail("Failed saving screenshot " + fname + " err=" + str(err))
	else:
		_log("Saved screenshot: " + fname)

func _wait_until(cond: Callable, timeout_s: float, label: String) -> bool:
	var deadline := Time.get_ticks_msec() + int(timeout_s * 1000.0)
	while Time.get_ticks_msec() < deadline:
		if cond.call():
			return true
		await _wait_frames(2)
	_fail("Timeout waiting for: " + label)
	return false

func _init() -> void:
	shot_dir = OS.get_environment("E2E_SHOT_DIR").strip_edges()
	if not shot_dir.is_empty():
		DirAccess.make_dir_recursive_absolute(shot_dir)
	call_deferred("_run")

func _page_node(base: String) -> Control:
	if main_node._overlay.has(base):
		return main_node._overlay[base]
	match base:
		"tank":
			return main_node._garage
		"guild":
			return main_node._guild
		"boss":
			return main_node._boss
		"pve":
			return main_node._pve
		"league":
			return main_node._league
		"territory":
			return main_node._territory
		"act":
			return main_node._act_hall
	return null

func _open_and_shot_page(page_id: String, shot_name: String, settle_s: float = 0.5) -> void:
	main_node._lobby.page_asked.emit(page_id)
	await _wait_sec(settle_s)
	var base := page_id.split(":")[0]
	var overlay := _page_node(base)
	_assert(overlay != null and overlay.visible, "Overlay should be visible for page: " + page_id)
	await _shot(shot_name)

func _close_page(page_id: String) -> void:
	var base := page_id.split(":")[0]
	var overlay := _page_node(base)
	if overlay != null:
		overlay.closed.emit()
	main_node._page = ""
	main_node._refresh()
	await _wait_frames(3)

func _dismiss_dialogs() -> void:
	var esc := InputEventKey.new()
	esc.keycode = KEY_ESCAPE
	esc.pressed = true
	root.push_input(esc)
	await _wait_frames(3)
	for child in main_node.get_children():
		if child is Control and child.visible and child != main_node._lobby and child != main_node._chat and not (child in main_node._overlay.values()):
			if child.has_method("close"):
				child.close()
			else:
				child.visible = false
	await _wait_frames(2)

func _walk_toward(b, target_pos: Vector2, max_sec: float = 1.8) -> void:
	var bv = main_node._battle_view
	var deadline := Time.get_ticks_msec() + int(max_sec * 1000.0)
	while Time.get_ticks_msec() < deadline:
		var me: Dictionary = b.tanks.get(b.self_id, {})
		var delta: Vector2 = target_pos - (me.pos as Vector2)
		if delta.length() <= 140.0:
			break
		bv._joystick = 0
		if absf(delta.x) >= absf(delta.y):
			bv._stick = Vector2(1.0 if delta.x > 0 else -1.0, 0.0)
		else:
			bv._stick = Vector2(0.0, 1.0 if delta.y > 0 else -1.0)
		await _wait_sec(0.15)
	bv._joystick = -1
	bv._stick = Vector2.ZERO
	await _wait_sec(0.2)

func _find_obstacle(b, tpls: Array[int], origin: Vector2) -> Dictionary:
	var best: Dictionary = {}
	var best_score: float = 1e12
	for npc: Dictionary in b.npcs.values():
		var tid: int = int(npc.get("id", 0))
		if tid >> 26 != 3:
			continue
		if int(npc.get("template", 0)) in tpls and not npc.get("dead", false):
			var dist: float = (npc.pos as Vector2).distance_to(origin)
			# Prefer candidates with fewer wall tiles along the line segment
			var walls := 0
			for s in range(1, 16):
				var p: Vector2 = origin.lerp(npc.pos, float(s) / 17.0)
				if not b.map.wall_faces(p).is_empty():
					walls += 1
			var score: float = walls * 10000.0 + dist
			if score < best_score:
				best_score = score
				best = npc
	return best

func _destroy_obstacle(b, label: String, tpls: Array[int]) -> bool:
	var me: Dictionary = b.tanks.get(b.self_id, {})
	var target_npc: Dictionary = _find_obstacle(b, tpls, me.pos)
	if target_npc.is_empty():
		_fail("No " + label + " obstacle found on map " + str(b.map_id))
		return false
	var tid: int = int(target_npc.id)
	var tpos: Vector2 = target_npc.pos
	var initial_hp: int = int(target_npc.hp)
	var snap_before: Dictionary = target_npc.duplicate()
	var blocked_by_target_before: bool = not b.map.can_move(tpos, {tid: snap_before})
	_assert(blocked_by_target_before, label + " should initially block movement when alive")
	_log("Targeting %s id=%d tpl=%d pos=%s hp=%d" % [label, tid, int(target_npc.template), str(tpos), initial_hp])

	var bv = main_node._battle_view
	# Move closer if far or blocked by walls
	if (tpos.distance_to(me.pos) > 300.0) or _los_wall_count(b, me.pos, tpos) > 0:
		await _walk_toward(b, tpos, 2.0)

	var damaged := false
	var min_hit_dist := INF
	for attempt in 10:
		if not b.npcs.has(tid) or b.npcs[tid].get("dead", false):
			break
		# Re-check LOS/reposition if first 2 shots didn't damage
		if attempt == 2 and not damaged:
			await _walk_toward(b, tpos, 1.5)
		me = b.tanks.get(b.self_id, {})
		var cur_pos: Vector2 = me.pos
		var cur_npc: Dictionary = b.npcs[tid]
		var before_hp: int = int(cur_npc.hp)
		bv.controls.aim = cur_npc.pos
		client.use_skill(0, cur_npc.pos, 0)
		for _step in 6:
			await _wait_sec(0.12)
			for fx: Dictionary in b.effects:
				if str(fx.get("kind", "")) == "hit":
					min_hit_dist = minf(min_hit_dist, (fx.pos as Vector2).distance_to(tpos))
		var present: bool = b.npcs.has(tid)
		var after_hp: int = int(b.npcs[tid].hp) if present else 0
		if not present or after_hp < before_hp:
			damaged = true
		_log("%s shot %d: present=%s hp=%d->%d (dist=%.1f hit_err=%.1f)" % [label, attempt + 1, str(present), before_hp, after_hp, cur_pos.distance_to(tpos), min_hit_dist if is_finite(min_hit_dist) else -1.0])
		if not present:
			break

	var survived: bool = b.npcs.has(tid) and not bool(b.npcs[tid].get("dead", false))
	_assert(damaged, label + " should take damage when hit")
	if is_finite(min_hit_dist):
		_assert(min_hit_dist <= 96.0, "%s hit explosion VFX should align with obstacle footprint (err=%.1fpx)" % [label, min_hit_dist])
	_assert(not b.npcs.has(tid), label + " should be removed from battle.npcs when destroyed (still present=" + str(b.npcs.has(tid)) + ")")
	_assert(not survived, label + " should be dead/gone")
	_assert(b.map.can_move(tpos, {tid: snap_before}) == false and b.map.can_move(tpos, {}), label + " footprint should become clear when obstacle is removed")
	return not b.npcs.has(tid)

func _los_wall_count(b, origin: Vector2, target: Vector2) -> int:
	var walls := 0
	for s in range(1, 16):
		var p: Vector2 = origin.lerp(target, float(s) / 17.0)
		if not b.map.wall_faces(p).is_empty():
			walls += 1
	return walls

func _run() -> void:
	var packed := load("res://main.tscn") as PackedScene
	if packed == null:
		_fail("Cannot load res://main.tscn")
		quit(1)
		return
	main_node = packed.instantiate() as Control
	root.add_child(main_node)
	await _wait_frames(4)

	client = main_node.client
	var gate = main_node._gate
	_assert(client.state == "login", "Initial state should be login")

	# 1. Gate Login + Register toggle verification
	await _wait_sec(0.4)
	await _shot("gate_login")
	gate.reg.activate("reg:open")
	await _wait_sec(0.35)
	_assert(gate.reg.on, "Register panel should open")
	await _shot("gate_register")
	gate.reg.activate("reg:close")
	await _wait_frames(3)
	_assert(not gate.reg.on, "Register panel should close")

	# 2. Sign in & enter Lobby
	gate.username.text = "e2etest01"
	gate.password.text = "e2epass123"
	gate._remember = false
	gate.sign_in()

	var ok_lobby := await _wait_until(func(): return client.state == "lobby" and main_node._lobby.visible, 25.0, "lobby visible")
	if not ok_lobby:
		await _shot("login_failed")
		await _finish()
		return
	await _wait_sec(0.7)
	_assert(bool(client.quests_loaded), "quests_loaded should be true after WorldEnter")
	# Verify restored bbar1 bottom bar (Main Lobby + HallScreen inside bar) + Thor/helper/avatar assets
	var lobby_bar = preload("res://ui/lobby_bar.gd")
	_assert(lobby_bar.art("shop") != null, "Restored dock must load bbar1 PNG pills")
	var lay_check: Dictionary = lobby_bar.layout("bright", Rect2(370, 662, 900, 58))
	_assert(not bool(lay_check.get("stack", true)), "bbar1 dock uses horizontal icon+text art pills")
	var garage_model = preload("res://ui/garage_model.gd")
	_assert(garage_model.face(main_node._pack.garage, 10192) == "leishen_pf02_garage_v2", "Thor skin 10192 must resolve to leishen_pf02_garage_v2")
	var ok_thor := await _wait_until(func(): return main_node._pack.picture("l/t/leishen_pf02_garage_v2.webp") != null, 6.0, "Thor leishen_pf02 portrait")
	_assert(ok_thor, "leishen_pf02_garage_v2.webp must load cleanly")
	_assert(garage_model.face(main_node._pack.garage, 313) == "lufei03_vn", "Luffy base 313 must resolve to lufei03_vn")
	var ok_luffy_base := await _wait_until(func(): return main_node._pack.picture("l/t/lufei03_vn.webp") != null, 6.0, "Luffy lufei03 portrait")
	_assert(ok_luffy_base, "lufei03_vn.webp must load cleanly")
	_assert(garage_model.face(main_node._pack.garage, 315) == "lufei05_vn", "Luffy skin 315 must resolve to lufei05_vn")
	var ok_luffy := await _wait_until(func(): return main_node._pack.picture("l/t/lufei05_vn.webp") != null, 6.0, "Luffy lufei05 portrait")
	_assert(ok_luffy, "lufei05_vn.webp must load cleanly")
	for helper_icon in ["l/it/icon_gongji_0100.webp", "l/it/icon_gongji_0500.webp", "l/it/icon_fangyu_0100.webp", "l/it/icon_fuzhu_0100.webp", "l/it/icon_zs_jinji.webp"]:
		var ok_icon := await _wait_until(func(): return main_node._pack.picture(helper_icon) != null, 6.0, "helper icon " + helper_icon)
		_assert(ok_icon, "Missing helper icon fallback for " + helper_icon)
	# Test buying stamina via Lobby '+' -> PayPower dialog
	var thew0: int = int(client.character.get("thew", 0))
	var silver0: int = int(client.currency.get("m_iSilver", 0))
	main_node._lobby._activate("stamina")
	await _wait_frames(3)
	var pp: Control = null
	for ch in main_node.get_children():
		if ch is Control and ch.visible and ch.has_method("cash_labels"):
			pp = ch
			break
	_assert(pp != null, "Clicking stamina '+' should open PayPower dialog")
	if pp != null:
		await _shot("page_pay_power")
		pp._activate("ok")
		var ok_thew := await _wait_until(func(): return int(client.character.get("thew", 0)) == thew0 + 200, 5.0, "stamina +200")
		_assert(ok_thew, "PayPower Confirm should add +200 stamina (%d -> %d)" % [thew0, int(client.character.get("thew", 0))])
		_assert(int(client.currency.get("m_iSilver", 0)) < silver0 or int(client.currency.get("m_iCash", 0)) > 0, "Stamina purchase should deduct tiered Xu Khoa / Xu cost")
		pp.close()
		await _wait_frames(2)

	await _shot("lobby_main")

	# Verify no visible sibling Control above _lobby blocks Lobby 'TÚI' & click opens Bag
	var bag_hit_rect: Rect2 = Rect2()
	for h in main_node._lobby._hits:
		if str(h[0]) == "nav:bag":
			bag_hit_rect = h[1]
			break
	_assert(bag_hit_rect.size.x > 0.0 and bag_hit_rect.size.y > 0.0, "Lobby 'nav:bag' must register a valid clickable hit rect")
	if bag_hit_rect.size.x > 0.0:
		var local_pt: Vector2 = bag_hit_rect.get_center()
		var screen_pt: Vector2 = main_node._lobby.get_viewport().get_final_transform() * main_node._lobby.get_global_transform_with_canvas() * local_pt
		var lobby_idx: int = main_node._lobby.get_index()
		for ci in range(lobby_idx + 1, main_node.get_child_count()):
			var sib: Node = main_node.get_child(ci)
			if sib is Control and sib.visible and sib.mouse_filter != Control.MOUSE_FILTER_IGNORE:
				var sib_pt: Vector2 = sib.get_global_transform_with_canvas().affine_inverse() * (main_node._lobby.get_global_transform_with_canvas() * local_pt)
				var hits_sib: bool = Rect2(Vector2.ZERO, sib.size).has_point(sib_pt) and (not sib.has_method("_has_point") or bool(sib._has_point(sib_pt)))
				_assert(not hits_sib, "Visible overlay sibling '%s' must not block Lobby 'nav:bag'" % sib.name)
		if DisplayServer.get_name() != "headless":
			root.warp_mouse(screen_pt)
			for pressed_state in [true, false]:
				var mb := InputEventMouseButton.new()
				mb.button_index = MOUSE_BUTTON_LEFT
				mb.pressed = pressed_state
				mb.position = screen_pt
				mb.global_position = screen_pt
				root.push_input(mb)
				await _wait_frames(2)
		else:
			for pressed_state in [true, false]:
				var mb := InputEventMouseButton.new()
				mb.button_index = MOUSE_BUTTON_LEFT
				mb.pressed = pressed_state
				mb.position = local_pt
				mb.global_position = local_pt
				main_node._lobby._gui_input(mb)
				await _wait_frames(2)
		var ok_bag_click := await _wait_until(func(): return main_node._overlay.has("bag") and main_node._overlay["bag"].visible, 5.0, "real click opens bag")
		_assert(ok_bag_click, "Clicking Lobby 'TÚI' hit rect must open Bag without overlay blocking")
		await _close_page("bag")

	# 3. Verify all Lobby UI overlays & fix regressions
	await _open_and_shot_page("shop:3", "page_shop_fashion", 0.7)
	var shop = main_node._shop
	_assert(shop._list.size() > 0, "Fashion shop tab (3) should list cosmetic items")
	var shop_model = preload("res://ui/shop_model.gd")
	var before_silver: int = shop_model.balance(client.currency, 2)
	var before_bag4: int = (client.bags.get(4, []) as Array).size()
	var buy_rec: Dictionary = {}
	for rec: Dictionary in shop._list:
		if shop_model.owned(rec, client.tanks, client.bags) == 0:
			buy_rec = rec
			break
	_assert(not buy_rec.is_empty(), "Should have at least one unowned cosmetic to purchase")
	if not buy_rec.is_empty():
		shop._open_buy(buy_rec)
		await _wait_frames(2)
		shop._confirm()
		await _wait_until(func(): return shop._pending.is_empty(), 8.0, "shop buy settle")
		var after_bag4: int = (client.bags.get(4, []) as Array).size()
		var after_silver: int = shop_model.balance(client.currency, 2)
		_assert(after_bag4 == before_bag4 + 1, "Purchased avatar item should increase bag[4] from %d to %d (got %d)" % [before_bag4, before_bag4 + 1, after_bag4])
		_assert(after_silver == before_silver - 100, "Silver should decrease by 100 (%d -> %d)" % [before_silver, after_silver])
		_assert(shop_model.owned(buy_rec, client.tanks, client.bags) == 1, "Newly purchased permanent cosmetic should show owned=1")
	shop._set_tab(9, 1)
	await _wait_sec(0.5)
	_assert(shop._list.size() > 0, "Decor shop tab (9) should list items")
	await _shot("page_shop_decor")
	for pair_tab in [[1, "page_shop_recommend"], [2, "page_shop_tank"], [7, "page_shop_skin"], [4, "page_shop_items"], [5, "page_shop_materials"], [6, "page_shop_helpers"]]:
		var gt_id: int = int(pair_tab[0])
		shop._set_tab(gt_id, 1)
		await _wait_sec(0.6)
		_assert(shop._list.size() > 0, "Shop tab %d should list real items (got %d)" % [gt_id, shop._list.size()])
		if gt_id == 4:
			shop._set_tab(gt_id, 100)
			await _wait_sec(0.5)
			_assert(shop._list.size() > 0, "Shop tab %d Xu Khoa (st=100) should list items" % gt_id)
			await _shot("page_shop_bound")
			shop._set_tab(gt_id, 1)
			await _wait_sec(0.4)
		if gt_id in [1, 2, 7, 4]:
			await _shot(str(pair_tab[1]))
		if gt_id == 4:
			var before_bag3: int = (client.bags.get(3, []) as Array).size()
			var item_rec: Dictionary = {}
			for rec: Dictionary in shop._list:
				if shop_model.spendable(rec, 0, client.currency) >= int(shop_model.tiers(rec, 0)[0].unit):
					item_rec = rec
					break
			if not item_rec.is_empty():
				shop._open_buy(item_rec)
				await _wait_frames(2)
				shop._confirm()
				await _wait_until(func(): return shop._pending.is_empty(), 8.0, "normal shop buy settle")
				_assert(int(client.bags.get(3, []).size()) >= before_bag3, "Normal shop purchase should succeed without losing bag")
			_assert(client.buy_goods(shop_model.BUY, 998006001, 1, 200, 1), "Buying The XK Thang (998006001) must send")
			var ok_xk := await _wait_until(func(): return int(client.character.get("cashback_times", 0)) > 0, 6.0, "monthly card cashback_times activated")
			_assert(ok_xk, "Buying 998006001 (The XK Thang) must activate cashback_times")
			_assert(client.buy_goods(shop_model.BUY, 998006003, 1, 70, 1), "Buying The VIP Tuan (998006003) must send")
			var ok_vip := await _wait_until(func(): return int(client.character.get("vipTime", 0)) > 0 and int(client.character.get("vipPoints", 0)) >= 50, 6.0, "vip card activated")
			_assert(ok_vip, "Buying 998006003 (The VIP Tuan) must activate vipTime and vipPoints")
		elif gt_id == 5:
			var bag_model = preload("res://ui/bag_model.gd")
			var mat_cont: int = int(bag_model.CONT.mat)
			var need_mat: int = maxi(0, 5 - bag_model.item_count(client.bags, 3000001, mat_cont))
			if need_mat > 0:
				await _wait_until(func(): return not shop._list.is_empty(), 3.0, "shop tab 5 populated")
				var mat_rec: Dictionary = {}
				for rec: Dictionary in shop._list:
					if int(rec.get("gid", 0)) == 950000256 or int(rec.get("tid", 0)) == 3000001:
						mat_rec = rec
						break
				if not mat_rec.is_empty():
					var mat_coin: int = shop_model.pay_coin(mat_rec, 0)
					var mat_unit: int = int(shop_model.tiers(mat_rec, 0)[0].unit)
					_assert(client.buy_goods(shop_model.buy_type(mat_rec, false), int(mat_rec.gid), mat_coin, mat_unit, need_mat), "Buying 3000001 material for conversion test must send")
				else:
					_assert(client.buy_goods(shop_model.BUY, 950000256, 3, 50, need_mat), "Fallback buying 950000256 (3000001) must send")
				await _wait_until(func(): return bag_model.item_count(client.bags, 3000001, mat_cont) >= 5, 6.0, "material 3000001 ready")
			var c3001_0: int = bag_model.item_count(client.bags, 3000001, mat_cont)
			var c3003_0: int = bag_model.item_count(client.bags, 3000003, mat_cont)
			var golden_0: int = int(client.currency.get("m_iGolden", 0))
			_assert(c3001_0 >= 5 and golden_0 >= 50, "Must have >=5x 3000001 (%d) and >=50 Bac (%d) to test convert_items" % [c3001_0, golden_0])
			if c3001_0 >= 5 and golden_0 >= 50:
				_assert(client.convert_items([[58, 1]], [[2, 50]]), "convert_items([[58, 1]], [[2, 50]]) must send")
				var ok_conv := await _wait_until(func(): return bag_model.item_count(client.bags, 3000003, mat_cont) == c3003_0 + 1, 6.0, "convert recipe 58")
				_assert(ok_conv, "Item conversion recipe 58 should output +1x 3000003")
				_assert(bag_model.item_count(client.bags, 3000001, mat_cont) == c3001_0 - 5, "Item conversion recipe 58 should consume 5x 3000001")
				_assert(int(client.currency.get("m_iGolden", 0)) == golden_0 - 50, "Item conversion recipe 58 should deduct 50 Bac")
	await _close_page("shop")

	for pair in [
		["tank", "page_garage"],
		["bag", "page_bag"],
		["crystal", "page_crystal"],
		["helper", "page_helper"],
		["friends", "page_friends"],
		["rank", "page_rank"],
		["board", "page_leaderboard"],
		["quest", "page_quest"],
		["events", "page_events"],
		["fair", "page_fair"],
		["settings", "page_settings"],
		["guild", "page_guild"],
		["boss", "page_world_boss"],
		["pve", "page_pve_hall"],
		["league", "page_league"],
		["territory", "page_territory"],
	]:
		var wait_s := 1.0 if pair[0] == "tank" else 0.7
		await _open_and_shot_page(pair[0], pair[1], wait_s)
		if pair[0] == "quest":
			_assert(main_node._quest._ready_data(), "Quest screen should finish loading instead of hanging")
			var q_total: int = 0
			for q_arr in main_node._quest._lists:
				q_total += int((q_arr as Array).size())
			_assert(q_total > 0, "Quest screen must list active quests (got %d)" % q_total)
			_assert(not main_node._quest._daily.is_empty(), "Daily activity quests must not be empty")
		elif pair[0] == "bag":
			var b = main_node._overlay["bag"]
			_assert(not str(b._rep_text).is_empty(), "Bag UY TÍN reputation should load")
			b._set_cat("fashion")
			await _wait_sec(0.35)
			if DisplayServer.get_name() != "headless":
				for h in b._hits:
					if str(h[0]).begins_with("card:"):
						var hover_pt: Vector2 = b.get_viewport().get_final_transform() * b.get_global_transform_with_canvas() * (h[1] as Rect2).get_center()
						root.warp_mouse(hover_pt)
						var mm := InputEventMouseMotion.new()
						mm.position = hover_pt
						mm.global_position = hover_pt
						root.push_input(mm)
						b.queue_redraw()
						await _wait_frames(4)
						_assert(b._tip.size() >= 4, "Hovering fashion card should show ItemTip")
						break
			await _shot("page_bag_fashion")
			if DisplayServer.get_name() != "headless":
				var clear_pt := Vector2(8.0, 8.0)
				root.warp_mouse(clear_pt)
				var mm_clear := InputEventMouseMotion.new()
				mm_clear.position = clear_pt
				mm_clear.global_position = clear_pt
				root.push_input(mm_clear)
			b._set_cat("honor")
			await _wait_sec(0.35)
			_assert(not client.achievements.is_empty(), "Bag achievements should sync from server")
			await _shot("page_bag_honor")
			b._set_cat("spray")
			await _wait_sec(0.35)
			var spray_ids: Array = []
			for k: String in b.pack.bag.get("sprays", {}):
				spray_ids.append(int(k))
			spray_ids.sort()
			_assert(not spray_ids.is_empty(), "Bag sprays catalog must not be empty")
			if not spray_ids.is_empty():
				b._activate("spray:%d" % int(spray_ids[0]))
				_assert(b._spray_pick == int(spray_ids[0]), "Selecting spray cell should update _spray_pick")
			await _wait_frames(3)
			await _shot("page_bag_spray")
		elif pair[0] == "events":
			_assert(not client.sign_in.is_empty(), "Events daily sign_in state (1400) should load")
			main_node._events._press_sign()
			var ok_sign := await _wait_until(func(): return int(client.sign_in.get("flag", 0)) != 0, 5.0, "daily check-in flag updated")
			_assert(ok_sign, "Daily check-in should mark today's bit in sign_in flag")
		elif pair[0] == "fair":
			var f = main_node._fair
			_assert(f._gift_state(1000, 20) == 0, "Fair gift chests must not show ĐÃ NHẬN at 0 spins")
			f._tab = 2
			f._open_tab()
			await _wait_until(func(): return not f._awards.is_empty() and f._user.has("ok"), 6.0, "fair prize awards loaded")
			_assert(not f._awards.is_empty(), "Fair DOi THUONG (prize tab) must show real awards")
			await _shot("page_fair_prize")
			f._prize_get(0)
			await _wait_until(func(): return f._user.get("complete", {}).has(1), 6.0, "award 1 claimed")
			_assert(f._user.get("complete", {}).has(1), "Award 1 claim should succeed and mark complete")
		await _close_page(pair[0])

	await _open_and_shot_page("mail", "page_mail", 0.5)
	main_node._mail._activate("tab:sent")
	await _wait_sec(0.4)
	await _shot("page_mail_sent")
	await _close_page("mail")

	# Verify lobby dialogs
	main_node._lobby.training_asked.emit()
	await _wait_sec(0.4)
	await _shot("dialog_training")
	await _dismiss_dialogs()

	main_node._lobby.history_asked.emit()
	await _wait_sec(0.5)
	await _shot("dialog_match_history")
	await _dismiss_dialogs()

	main_node._lobby.reputation_asked.emit()
	await _wait_sec(0.4)
	await _shot("dialog_reputation")
	await _dismiss_dialogs()

	main_node._lobby.master_asked.emit()
	await _wait_sec(0.4)
	await _shot("dialog_master")
	await _dismiss_dialogs()

	main_node._lobby.challenge_asked.emit()
	await _wait_until(func(): return client.challenge_loaded, 6.0, "challenge dialog loaded")
	_assert(client.challenge_loaded and not (client.challenge.get("enemies", []) as Array).is_empty(), "Challenge arena must load opponent cards")
	await _wait_sec(0.4)
	await _shot("dialog_challenge")
	await _dismiss_dialogs()

	# 4. Arena Hall, Act Hall, Room, Tank Select
	_log("Opening Arena & Act Hall...")
	client.open_hall()
	var ok_hall := await _wait_until(func(): return client.state == "hall" and main_node._arena.visible, 10.0, "hall visible")
	if not ok_hall:
		await _finish()
		return
	await _wait_sec(0.5)
	await _shot("arena_hall")

	main_node._arena.page_asked.emit("act")
	await _wait_sec(0.5)
	await _shot("act_hall")
	main_node._act_hall.closed.emit()
	await _wait_frames(3)

	_log("Creating battle room on Map 1...")
	client.create_room("E2E Test Room", 0, 1, 1, 0)
	var ok_room := await _wait_until(func(): return client.state == "room" and main_node._room_view.visible, 10.0, "room visible")
	if not ok_room:
		await _finish()
		return
	await _wait_sec(0.4)
	client.set_map(1)
	var ok_heads := await _wait_until(func():
		var members: Dictionary = client.room_state.members
		if members.size() < 2:
			return false
		for mid: Variant in members:
			var who: Dictionary = members[mid].get("data", {}).get("charData", {})
			if main_node._room_view._head(who) == null:
				return false
		return true
	, 8.0, "room member avatars loaded")
	_assert(ok_heads, "Every room member avatar should resolve to a non-null Texture2D")
	await _wait_sec(0.5)
	await _shot("room_view")

	_log("Room state before start: state=%s is_host=%s pair_scene=%s" % [client.state, str(client.room_state.is_host()), str(client.pair_scene)])
	client.start_room()
	var ok_pick_or_battle := await _wait_until(func(): return client.state == "battle" or (main_node._select_tank != null and main_node._select_tank.visible), 10.0, "select_tank or battle")
	if not ok_pick_or_battle:
		_log("After start_room timeout: state=%s pair_scene=%s select_vis=%s" % [client.state, str(client.pair_scene), str(main_node._select_tank.visible if main_node._select_tank != null else false)])
		await _finish()
		return

	if client.state != "battle":
		await _wait_sec(0.5)
		client.pick_tank(10000041)
		await _wait_sec(0.5)
		await _shot("select_tank")
		client.lock_tank()
		var ok_battle := await _wait_until(func(): return client.state == "battle", 15.0, "enter battle")
		if not ok_battle:
			await _finish()
			return

	await _wait_sec(0.8)
	await _shot("battle_loading")

	var ok_started := await _wait_until(func(): return client.battle.started and not main_node._battle_view._loading.visible, 25.0, "battle started")
	if not ok_started:
		await _shot("battle_load_stuck")
		await _finish()
		return

	await _wait_sec(2.0)
	await _shot("battle_active")

	# 5. Battle integrity assertions (NO ghost 0x0E000000 static NPCs!)
	var b = client.battle
	var dupes := 0
	for id: int in b.npcs:
		if (id & 0x02000000) != 0 and (id >> 26) == 3:
			dupes += 1
	_assert(dupes == 0, "Expected 0 duplicate 0x0E000000 static NPCs, found " + str(dupes))
	_log("Map=%d npcs=%d tanks=%d ghost_dupes=%d" % [b.map_id, b.npcs.size(), b.tanks.size(), dupes])

	# Wait for intro lock
	await _wait_sec(3.2)

	var me: Dictionary = b.tanks.get(b.self_id, {})
	var start_pos: Vector2 = me.pos
	var ev_down := InputEventKey.new()
	ev_down.keycode = KEY_D
	ev_down.physical_keycode = KEY_D
	ev_down.pressed = true
	Input.parse_input_event(ev_down)
	await _wait_sec(0.45)
	var ev_up := InputEventKey.new()
	ev_up.keycode = KEY_D
	ev_up.physical_keycode = KEY_D
	ev_up.pressed = false
	Input.parse_input_event(ev_up)
	await _wait_sec(0.25)
	_assert(me.pos != start_pos, "Player tank should move (pos=%s)" % str(me.pos))

	# 6. Box & Fence Destruction E2E
	await _destroy_obstacle(b, "Box", [2003, 2004])
	await _shot("battle_after_box_break")

	await _destroy_obstacle(b, "Fence", [2009, 2010, 2018, 2019])
	await _shot("battle_after_fence_break")

	# 7. Skills (LMB, E, Space, R) via real keyboard/mouse + VFX verification
	var bv_fx = main_node._battle_view
	var aim_world: Vector2 = (me.pos as Vector2).move_toward(b.map.extent * 0.5, 220.0)
	var aim_screen: Vector2 = bv_fx._offset + aim_world * bv_fx._zoom
	root.warp_mouse(aim_screen)
	await _wait_frames(2)
	_assert(not bv_fx.pack.buff(380301).is_empty(), "buff 380301 (buff_liao_k01) must be registered")
	_assert(not bv_fx.pack.skill(318401).is_empty() and not bv_fx.pack.skill(331201).is_empty(), "Missing sub-skill VFX aliases (318401, 331201) must resolve")
	var skill_fx_seen := 0
	for kspec in [[0, "LMB", 0], [1, "E", KEY_E], [2, "Space", KEY_SPACE]]:
		var slot: int = int(kspec[0])
		var kname: String = str(kspec[1])
		var kcode: int = int(kspec[2])
		if not b.skills.has(slot):
			continue
		if slot != 0:
			await _wait_until(func(): return b.cooldown(slot) <= 0.0, 4.0, kname + " off cooldown")
		var before_se: int = b.skill_events
		var before_bul: int = b.bullets.size()
		var saw_bul_tpl := false
		var saw_bul_cached := false
		if kcode == 0:
			client.use_skill(slot, aim_world, 0)
		else:
			var kev_down := InputEventKey.new()
			kev_down.keycode = kcode
			kev_down.physical_keycode = kcode
			kev_down.pressed = true
			Input.parse_input_event(kev_down)
			await _wait_frames(3)
			var kev_up := InputEventKey.new()
			kev_up.keycode = kcode
			kev_up.physical_keycode = kcode
			kev_up.pressed = false
			Input.parse_input_event(kev_up)
			await _wait_frames(3)
			if bv_fx.controls.selected == slot and b.skill_events == before_se:
				client.use_skill(slot, aim_world, 0)
		var deadline_sk := Time.get_ticks_msec() + 800
		while Time.get_ticks_msec() < deadline_sk:
			await _wait_sec(0.05)
			if b.effects.size() > 0 or b.bullets.size() > before_bul or b.skill_events > before_se:
				skill_fx_seen += 1
			for bul in b.bullets.values():
				if int(bul.get("shooter", -1)) == b.self_id and int(bul.get("template", 0)) == int(b.skills[slot].nPropsId):
					saw_bul_tpl = true
					var ex: Dictionary = bv_fx._fx.prepare(bul, b)
					if not str(ex.get("b", "")).is_empty() and not bv_fx.pack.effect_cached(str(ex.get("b", ""))).is_empty():
						saw_bul_cached = true
			if saw_bul_cached or (kcode == 0 and (b.effects.size() > 0 or b.bullets.size() > before_bul)):
				break
		if kname in ["E", "Space"] and not me.get("dead", false):
			_assert(saw_bul_tpl and saw_bul_cached, "User key %s bullet VFX should load and cache cleanly (tpl=%s cached=%s)" % [kname, str(saw_bul_tpl), str(saw_bul_cached)])
	_assert(skill_fx_seen > 0, "Casting battle skills should spawn bullets or skill VFX effects")
	await _shot("battle_skills_vfx")
	if b.skills.has(10) and not me.get("dead", false):
		await _wait_until(func(): return b.cooldown(10) <= 0.0, 4.0, "R off cooldown")
		var before_r_se: int = b.skill_events
		var r_down := InputEventKey.new()
		r_down.keycode = KEY_R
		r_down.physical_keycode = KEY_R
		r_down.pressed = true
		Input.parse_input_event(r_down)
		await _wait_frames(3)
		var r_up := InputEventKey.new()
		r_up.keycode = KEY_R
		r_up.physical_keycode = KEY_R
		r_up.pressed = false
		Input.parse_input_event(r_up)
		var rain_item := false
		var rain_loaded := false
		var deadline_r := Time.get_ticks_msec() + 2000
		while Time.get_ticks_msec() < deadline_r:
			await _wait_sec(0.08)
			for npc in b.npcs.values():
				var tpl: int = int(npc.get("template", 0))
				if tpl in [315403, 525403] and not bool(npc.get("dead", true)):
					rain_item = true
					var item_key: String = str(bv_fx.pack.item(tpl).get("o", ""))
					if not item_key.is_empty():
						bv_fx.pack.effect(item_key)
						if not bv_fx.pack.effect_cached(item_key).is_empty():
							rain_loaded = true
							break
			if rain_loaded:
				break
		_assert(b.skill_events > before_r_se, "Pressing R should emit skill event")
		_assert(rain_item, "Legolas R should spawn alive arrow-rain scene item VFX (315403/525403)")
		_assert(rain_loaded, "Legolas R arrow-rain sprite sheet should load and render")
		await _shot("battle_skill_r_vfx")

	# Spray paint cooldown (F key)
	var sprays_before: int = b.sprays.size()
	_assert(b.spray_left() == 0.0, "Spray paint should start off cooldown")
	var f_down := InputEventKey.new()
	f_down.keycode = KEY_F
	f_down.physical_keycode = KEY_F
	f_down.pressed = true
	Input.parse_input_event(f_down)
	await _wait_frames(3)
	var f_up := InputEventKey.new()
	f_up.keycode = KEY_F
	f_up.physical_keycode = KEY_F
	f_up.pressed = false
	Input.parse_input_event(f_up)
	var ok_spray := await _wait_until(func(): return b.sprays.size() == sprays_before + 1, 5.0, "first spray placed")
	_assert(ok_spray, "Pressing F off cooldown should place a spray paint decal")
	_assert(b.spray_left() > 0.0, "Spray paint should enter cooldown after spraying")
	Input.parse_input_event(f_down)
	await _wait_frames(3)
	Input.parse_input_event(f_up)
	await _wait_sec(0.25)
	_assert(b.sprays.size() == sprays_before + 1, "Pressing F during cooldown must not place another spray")
	_assert(not b.tips.is_empty() and str(b.tips[-1].text).begins_with("Phun sơn đang hồi"), "Pressing F during cooldown should show cooldown tip")

	main_node._battle_view.toggle_score_board()
	await _wait_frames(4)
	_assert(main_node._battle_view.score_board.visible, "Scoreboard should become visible")
	await _shot("battle_scoreboard")
	main_node._battle_view.toggle_score_board()
	await _wait_frames(2)

	main_node._battle_view.toggle_menu()
	await _wait_frames(4)
	_assert(main_node._battle_view._settings.visible, "Battle settings menu should open")
	await _shot("battle_settings")
	main_node._battle_view.toggle_menu()
	await _wait_frames(2)

	main_node._battle_view.ask_exit()
	await _wait_frames(3)
	_assert(main_node._battle_view.exit_ask.visible, "Mid-battle exit confirmation dialog should open")
	await _shot("battle_exit_confirm")
	main_node._battle_view.exit_ask._activate("ok")
	await _wait_until(func(): return client.state in ["room", "hall", "lobby"], 10.0, "exit pvp battle")
	await _wait_sec(0.5)
	await _shot("after_battle_exit")

	# Leave room cleanly to test PvE battle entry
	if client.state == "room":
		client.leave_room()
		await _wait_until(func(): return client.state in ["hall", "lobby"], 10.0, "leave room")
	if client.state == "hall":
		client.back_to_lobby()
		await _wait_until(func(): return client.state == "lobby", 10.0, "back to lobby for pve")

	# 8. PvE Solo Battle flow (clicking Solo city 10100 -> map 201, consumes 10 stamina)
	var thew_before_pve: int = int(client.character.get("thew", 0))
	await _open_and_shot_page("pve", "page_pve_hall_reopen", 0.5)
	main_node._pve._open_city(10100)
	_log("Testing PvE solo battle city=10100 -> map=201")
	var ok_pve_battle := await _wait_until(func(): return client.state == "battle" and client.battle.started and not main_node._battle_view._loading.visible, 25.0, "pve battle started")
	if ok_pve_battle:
		await _wait_sec(1.0)
		_assert(int(client.battle.map_id) == 201, "PvE map_id should be 201 (got %d)" % int(client.battle.map_id))
		_assert(int(client.character.get("thew", 0)) == thew_before_pve - 10, "PvE map 201 must consume 10 stamina (%d -> %d)" % [thew_before_pve, int(client.character.get("thew", 0))])
		_assert(client.battle.spray_left() == 0.0, "Spray paint cooldown must reset at start of new battle")
		_assert(client.request_spray(), "First spray in new battle should succeed")
		var ok_pve_spray := await _wait_until(func(): return client.battle.sprays.size() == 1, 5.0, "pve spray placed")
		_assert(ok_pve_spray, "Server should accept spray in new battle after cooldown reset")
		_assert(not client.request_spray(), "Immediate second spray in PvE battle must be blocked by cooldown")
		await _shot("pve_battle_active")
		main_node._battle_view.ask_exit()
		await _wait_frames(3)
		if main_node._battle_view.exit_ask.visible:
			main_node._battle_view.exit_ask._activate("ok")
		await _wait_until(func(): return client.state in ["hall", "lobby", "room"], 10.0, "exit pve battle")
		# Verify 2-coin stamina purchase (Xu + Xu Khoa) also succeeds post-PvE
		var cash_now: int = int(client.currency.get("m_iCash", 0))
		var silver_now: int = int(client.currency.get("m_iSilver", 0))
		var cash_part: int = 10 if cash_now >= 10 else 0
		var silver_part: int = 30 - cash_part
		if silver_now >= silver_part:
			var thew_pre2: int = int(client.character.get("thew", 0))
			var split_coins: Array = [[3, silver_part], [1, cash_part]] if cash_part > 0 else [[3, silver_part]]
			_assert(client.buy_thew(split_coins), "Post-PvE split buy_thew should send")
			var ok_thew2 := await _wait_until(func(): return int(client.character.get("thew", 0)) == thew_pre2 + 200, 5.0, "post-pve split stamina +200")
			_assert(ok_thew2, "Post-PvE split stamina purchase should add +200 stamina")

	await _finish()

func _finish() -> void:
	_log("=== E2E SUMMARY ===")
	_log("Screenshots saved: " + str(shot_index))
	_log("Failures: " + str(failures.size()))
	for f in failures:
		print("  FAIL: ", f)
	if is_instance_valid(main_node):
		main_node.queue_free()
		await _wait_frames(2)
	quit(1 if not failures.is_empty() else 0)
