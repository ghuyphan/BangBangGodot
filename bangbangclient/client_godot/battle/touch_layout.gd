extends RefCounted
























const Settings = preload("res://settings.gd")
const St2Skin = preload("res://ui/st2_skin.gd")
const Atlas = preload("res://ui/settings_atlas.gd")
const SafeArea = preload("res://ui/safe_area.gd")
const GAME_LABEL: Font = preload("res://assets/fonts/LCBBSans-Bold.ttf")
const STAGE: Vector2 = Vector2(1266, 600)
const KEYS: Array[String] = ["fire", "auto", "b0", "b1", "b2", "b3", "b4", "stick", "zoom", "ping", "chat"]
const K_MIN: float = 0.8
const K_MAX: float = 1.3
const K_LOW: float = 0.6
const EDGE: float = 24.0
const SLOTS: int = 3
const PAD_DEFAULT: int = 40
const PAD_SKILL: Vector2 = Vector2(-1.2, 0.0)
const PAD_STICK: Vector2 = Vector2(1.2, -0.6)


const SETTINGS_READS: Array[String] = ["tc_btn_scale", "tc_btn_alpha", "tc_layout", "tc_layout_0", "tc_layout_1", "tc_layout_2", 
	"tc_mm_side", "tc_mm_scale", "tc_target_info", "tc_tips", "tc_chat", "tc_pad_skill", "tc_pad_stick"]




const TARGET_SHOW: float = 3.0

static var forced: Dictionary = {}

static var editing: Variant = null
static var _src: String = ""
static var _parsed: Dictionary = {}
static var _scale: float = -1.0

const V1_RE_SHIFT: Vector2 = Vector2(74.5, -65)

const CLUSTER: Array[String] = ["fire", "auto", "b0", "b1", "b2", "b3", "b4"]


const V2_HOME: Dictionary = {"auto": [Vector2(-92, 66), 26.0], "b0": [Vector2(-137, -82), 42.0], "b1": [Vector2(-62.5, -147), 42.0], 
	"b2": [Vector2(36, -156), 48.0], "b3": [Vector2(-159.4, 14), 38.0], "b4": [Vector2(-236, -120), 38.0]}
const V3_HOME: Dictionary = {"auto": [Vector2(-131, 48), 26.0], "b0": [Vector2(-249, 22), 52.5], "b1": [Vector2(-159, -133), 52.5], 
	"b2": [Vector2(-4, -223), 52.5], "b3": [Vector2(-400, 24), 38.0], "b4": [Vector2(-520, 24), 38.0]}

static func pref(key: String, fallback: Variant) -> Variant:
	if forced.has(key):
		return forced[key]
	var v: Variant = Settings.value(key)
	return fallback if v == null else v

static func unit(size: Vector2) -> float:
	return minf(size.x / STAGE.x, size.y / STAGE.y)

static func slot() -> int:
	return clampi(int(pref("tc_layout", 0)), 0, SLOTS - 1)


static func parse(text: String) -> Dictionary:
	var out: Dictionary = {}
	if text.is_empty():
		return out
	var data: Variant = JSON.parse_string(text)
	if not (data is Dictionary) or not (int(data.get("v", 0)) in [1, 2, 3]) or not (data.get("e") is Dictionary):
		return out
	var e: Dictionary = data.e
	for key: String in KEYS:
		var row: Variant = e.get(key)
		if not (row is Array) or row.size() != 3:
			continue
		var ok: bool = true
		for n: Variant in row:
			if not (n is float or n is int) or not is_finite(float(n)):
				ok = false
		if not ok:
			continue
		var off: Vector2 = Vector2(clampf(float(row[0]), - STAGE.x, STAGE.x), clampf(float(row[1]), - STAGE.y, STAGE.y))
		out[key] = [off, clampf(float(row[2]), K_MIN if int(data.v) < 3 else K_LOW, K_MAX)]
	if int(data.v) == 1 and (out.has("b0") or out.has("b1")):
		var shift: Vector2 = V1_RE_SHIFT * scale()
		var row_r: Array = out.get("b0", [Vector2.ZERO, 1.0])
		var row_e: Array = out.get("b1", [Vector2.ZERO, 1.0])
		out["b0"] = [(row_r[0] as Vector2) + shift, row_r[1]]
		out["b1"] = [(row_e[0] as Vector2) - shift, row_e[1]]
	if int(data.v) < 3:
		var custom: bool = false
		for key: String in CLUSTER:
			custom = custom or out.has(key)
		if custom:
			for key: String in V2_HOME:
				var row: Array = out.get(key, [Vector2.ZERO, 1.0])
				var keep: Vector2 = ((V2_HOME[key][0] as Vector2) - (V3_HOME[key][0] as Vector2)) * scale()
				out[key] = [(row[0] as Vector2) + keep, clampf(float(row[1]) * float(V2_HOME[key][1]) / float(V3_HOME[key][1]), K_LOW, K_MAX)]
	return out


static func encode(entries: Dictionary) -> String:
	var e: Dictionary = {}
	for key: String in KEYS:
		if not entries.has(key):
			continue
		var off: Vector2 = entries[key][0]
		var k: float = snappedf(clampf(float(entries[key][1]), K_LOW, K_MAX), 0.05)
		off = Vector2(snappedf(off.x, 0.1), snappedf(off.y, 0.1))
		if off == Vector2.ZERO and is_equal_approx(k, 1.0):
			continue
		e[key] = [off.x, off.y, k]
	return "" if e.is_empty() else JSON.stringify({"v": 3, "e": e})


static func layout() -> Dictionary:
	if editing != null:
		return editing.e
	var src: String = str(pref("tc_layout_%d" % slot(), ""))
	var sc: float = scale()
	if src != _src or sc != _scale:
		_src = src
		_scale = sc
		_parsed = parse(src)
	return _parsed


static func at(key: String, size: Vector2, home: Vector2, radius: float) -> Vector2:
	var row: Variant = layout().get(key)
	var offset: Vector2 = row[0] if row != null else Vector2.ZERO
	var u: float = unit(size)
	return fit_center(size, home + offset * u, radius + maxf(1.0, 2.0 * u))


static func fit_center(size: Vector2, point: Vector2, radius: float) -> Vector2:
	var inset: Vector4 = SafeArea.inset(size)
	var start: Vector2 = Vector2(inset.x, inset.y)
	var end: Vector2 = size - Vector2(inset.z, inset.w)
	var available: Vector2 = end - start
	var margin: Vector2 = Vector2.ONE * maxf(EDGE * unit(size), radius)
	margin = margin.min(available / 2.0)
	return point.clamp(start + margin, end - margin)


static func mm_right() -> bool:
	return str(pref("tc_mm_side", "left")) == "right"


static func mm_scale() -> float:
	return mm_base() * map_zoom


static func mm_base() -> float:
	return clampf(float(pref("tc_mm_scale", 100)) / 100.0, K_MIN, K_MAX)



static var map_zoom: float = 1.0

static func target_info() -> bool:
	return bool(pref("tc_target_info", false))

static func tips_on() -> bool:
	return bool(pref("tc_tips", true))

static func chat_on() -> bool:
	return bool(pref("tc_chat", true))


static func scale() -> float:
	return clampf(float(pref("tc_btn_scale", 100)) / 100.0, K_MIN, K_MAX)


static func k(key: String) -> float:
	var row: Variant = layout().get(key)
	var own: float = float(row[1]) if row != null else 1.0
	return own if key == "stick" else scale() * own


static func pad(which: String) -> float:
	var key: String = "tc_pad_" + which
	if editing != null and (editing as Dictionary).has(key):
		return clampf(float(editing[key]), 0.0, 100.0)
	return clampf(float(pref(key, PAD_DEFAULT)), 0.0, 100.0)


static func pad_shift(which: String) -> Vector2:
	return (PAD_STICK if which == "stick" else PAD_SKILL) * pad(which)


static func alpha() -> float:
	if editing != null:
		return float(editing.a)
	return clampf(float(pref("tc_btn_alpha", 100)) / 100.0, 0.3, 1.0)


static func fade(c: Color, a: float) -> Color:
	return Color(c, c.a * a)



static func set_editing(value: Variant) -> void :
	editing = value

static func open_layout_editor(host: Node) -> void :
	if host == null or not host.is_inside_tree():
		return
	var root: Window = host.get_tree().root
	for old: Node in root.get_children():
		if old.name == "TouchLayoutEditor":
			return
	var layer: CanvasLayer = CanvasLayer.new()
	layer.name = "TouchLayoutEditor"
	layer.layer = 120
	var ed: Editor = Editor.new()
	ed.name = "Editor"
	ed.source = host as Control
	layer.add_child(ed)
	root.add_child(layer)


class Editor extends Control:
	const KIT_BG: Color = Color("061a33")
	const PICK: Color = Color("ffb630")
	const NAMES: Dictionary = {"b0": "Chiêu 1", "b1": "Chiêu 2", "b2": "Chiêu cuối", "b3": "Guild", "b4": "Về thành",
		"zoom": "Bản đồ", "ping": "Ping", "chat": "Chat"}
	const LABEL_OF: Dictionary = {"fire": "Nút bắn", "auto": "Tự bắn", "b0": "Chiêu 1", "b1": "Chiêu 2", "b2": "Chiêu cuối",
		"b3": "Chiêu Guild", "b4": "Về thành", "stick": "Cần di chuyển", "zoom": "Thu phóng bản đồ", "ping": "Ping nhanh", "chat": "Chat lẹ"}
	var lq: Script = null
	var qp: Script = null
	var L = null
	var drafts: Array = []
	var source: Control
	var source_color: Color
	var touch_art: RefCounted
	var hud_skin: Script
	var toolbar_hidden: bool = false
	var toolbar_bounds: Rect2 = Rect2()
	var view_slot: int = 0
	var a: float = 1.0
	var pick: String = "fire"
	var grab: String = ""
	var grab_from: Vector2 = Vector2.ZERO
	var grab_off: Vector2 = Vector2.ZERO
	var moved: bool = false
	var touch_id: int = -1
	var hits: Array = []
	var saved: bool = false
	var pads: Dictionary = {"skill": PAD_DEFAULT, "stick": PAD_DEFAULT}
	var slider: String = ""
	var tracks: Dictionary = {}

	func _ready() -> void :
		set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
		resized.connect(queue_redraw)
		mouse_filter = Control.MOUSE_FILTER_STOP
		lq = load("res://battle/touch_lq.gd")
		touch_art = lq.new()
		hud_skin = load("res://battle/battle_hud.gd")
		if is_instance_valid(source) and source.has_method("_lq_face"):
			source_color = source.modulate
			source.modulate.a = 0.0
		qp = load("res://battle/quick_ping.gd")
		L = load("res://battle/touch_layout.gd")
		drafts.clear()
		for i in range(SLOTS):
			drafts.append(L.parse(str(L.pref("tc_layout_%d" % i, ""))))
		view_slot = L.slot()
		a = clampf(float(L.pref("tc_btn_alpha", 100)) / 100.0, 0.3, 1.0)
		for which: String in pads:
			pads[which] = clampi(int(L.pref("tc_pad_" + which, PAD_DEFAULT)), 0, 100)
		_sync()

	func _exit_tree() -> void :
		if is_instance_valid(source) and source.has_method("_lq_face"):
			source.modulate = source_color
		if L != null:
			L.set_editing(null)

	func _sync() -> void :
		L.set_editing({"e": drafts[view_slot], "a": a, "tc_pad_skill": pads.skill, "tc_pad_stick": pads.stick})
		queue_redraw()

	func _u() -> float:
		return L.unit(size)


	func shape(key: String) -> Array:
		match key:
			"fire":
				return [lq.fire_center(size), lq.fire_r(size)]
			"auto":
				return [lq.auto_center(size), lq.auto_r(size)]
			"stick":
				return [lq.stick_idle(size), lq.stick_r(size)]
			"zoom", "ping", "chat":
				var box: Rect2 = qp.button_rect(size, key)
				return [box.get_center(), box.size.x / 2.0]
		return lq.button(size, int(key.substr(1)))

	func home(key: String) -> Vector2:
		return qp.home(size, key) if key in ["zoom", "ping", "chat"] else lq.home(size, key)

	func element_at(p: Vector2) -> String:
		var best: String = ""
		var best_d: float = INF
		for key: String in KEYS:
			var s: Array = shape(key)
			if _covered_by_toolbar(s):
				continue
			var d: float = p.distance_to(s[0])
			if d <= maxf(float(s[1]) * 1.15, 30.0 * _u()) and d < best_d:
				best = key
				best_d = d
		return best


	func _input(event: InputEvent) -> void :
		if not is_visible_in_tree():
			return
		if event.is_action_pressed("ui_cancel"):
			close(false)
			get_viewport().set_input_as_handled()
			return
		if event is InputEventScreenTouch:
			if event.pressed and touch_id < 0:
				touch_id = event.index
				touch_down(event.position)
			elif not event.pressed and event.index == touch_id:
				touch_id = -1
				touch_up(event.position)
			get_viewport().set_input_as_handled()
		elif event is InputEventScreenDrag:
			if event.index == touch_id:
				touch_move(event.position)
			get_viewport().set_input_as_handled()
		elif event is InputEventMouse and event.device != InputEvent.DEVICE_ID_EMULATION:
			if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT:
				if event.pressed:
					touch_down(event.position)
				else:
					touch_up(event.position)
			elif event is InputEventMouseMotion and (grab != "" or slider != ""):
				touch_move(event.position)
			get_viewport().set_input_as_handled()
		elif event is InputEventMouse:
			get_viewport().set_input_as_handled()

	func _notification(what: int) -> void :
		if what == NOTIFICATION_WM_GO_BACK_REQUEST and is_inside_tree():
			close(false)

	func touch_down(p: Vector2) -> void :
		for h: Array in hits:
			if (h[0] as Rect2).has_point(p):
				if str(h[1]).begins_with("pad:"):
					slider = str(h[1]).substr(4)
					slide_to(p)
					return
				press_bar(str(h[1]))
				return
		var key: String = element_at(p)
		if key != "":
			pick = key
			grab = key
			grab_from = p
			grab_off = ((shape(key)[0] as Vector2) - home(key)) / _u()
			moved = false
		queue_redraw()

	func touch_move(p: Vector2) -> void :
		if slider != "":
			slide_to(p)
			return
		if grab == "":
			return
		var u: float = _u()
		if u <= 0.0:
			return
		var row: Array = drafts[view_slot].get(grab, [Vector2.ZERO, 1.0]).duplicate()
		var want: Vector2 = home(grab) + grab_off * u + (p - grab_from)
		want = L.fit_center(size, want, float(shape(grab)[1]) + 7.0 * u)
		row[0] = (want - home(grab)) / u
		drafts[view_slot][grab] = row
		moved = true
		_sync()

	func touch_up(_p: Vector2) -> void :
		grab = ""
		slider = ""
		queue_redraw()


	func slide_to(p: Vector2) -> void :
		var r: Rect2 = tracks.get(slider, Rect2())
		if r.size.x <= 0.0:
			return
		pads[slider] = roundi(clampf((p.x - r.position.x) / r.size.x, 0.0, 1.0) * 20.0) * 5
		_sync()

	func press_bar(id: String) -> void :
		if id.begins_with("slot:"):
			view_slot = clampi(int(id.substr(5)), 0, SLOTS - 1)
		elif id == "toolbar":
			toolbar_hidden = not toolbar_hidden
		elif id == "panel":
			return
		elif id == "reset":
			drafts[view_slot] = {}
			pads = {"skill": PAD_DEFAULT, "stick": PAD_DEFAULT}
		elif id == "k-" or id == "k+":
			var row: Array = drafts[view_slot].get(pick, [Vector2.ZERO, 1.0]).duplicate()
			row[1] = clampf(snappedf(float(row[1]) + (0.05 if id == "k+" else -0.05), 0.05), minf(K_MIN, float(row[1])), K_MAX)
			drafts[view_slot][pick] = row
		elif id == "a-" or id == "a+":
			a = clampf(snappedf(a + (0.05 if id == "a+" else -0.05), 0.05), 0.3, 1.0)
		elif id == "save":
			save()
			close(true)
			return
		elif id == "exit":
			close(false)
			return
		_sync()


	func save() -> void :
		for i in range(SLOTS):
			Settings.put("tc_layout_%d" % i, L.encode(drafts[i]), false)
		Settings.put("tc_layout", view_slot, false)
		Settings.put("tc_btn_alpha", roundi(a * 100.0 / 5.0) * 5, false)
		Settings.put("tc_pad_skill", int(pads.skill), false)
		Settings.put("tc_pad_stick", int(pads.stick), false)
		Settings.save()
		saved = true

	func close(_kept: bool) -> void :
		if L != null:
			L.set_editing(null)
		var layer: Node = get_parent()
		if layer != null and layer.name == "TouchLayoutEditor":
			layer.queue_free()
		else:
			queue_free()


	func _draw() -> void:
		var u: float = _u()
		if u <= 0.0:
			return
		draw_rect(Rect2(Vector2.ZERO, size), Color(KIT_BG, 0.34))
		var grid: Color = Color(1, 1, 1, 0.10)
		var step: float = maxf(26.0, 50.0 * u)
		for i in range(1, ceili(size.x / step)):
			draw_line(Vector2(i * step, 0), Vector2(i * step, size.y), grid)
		for i in range(1, ceili(size.y / step)):
			draw_line(Vector2(0, i * step), Vector2(size.x, i * step), grid)
		_bar()
		for key: String in KEYS:
			var s: Array = shape(key)
			if not _covered_by_toolbar(s):
				_element(key, u, s)


	func _covered_by_toolbar(s: Array) -> bool:
		var c: Vector2 = s[0]
		var r: Vector2 = Vector2.ONE * (float(s[1]) + 7.0 * _u())
		return toolbar_bounds.intersects(Rect2(c - r, r * 2.0))


	func _skill_texture(ordinal: int) -> Texture2D:
		if not is_instance_valid(source) or not source.has_method("vote_state") or source.client == null or source.pack == null:
			return null
		var battle: Variant = source.client.battle
		var slots: Array[int] = [10 if battle.skills.has(10) else 3, 1, 2, 13 if battle.skills.has(13) else 4, 12]
		var skill: Dictionary = battle.skills.get(slots[ordinal], {})
		var prop_id: int = int(skill.get("nPropsId", 0))
		if prop_id <= 0:
			return null
		var info: Array = source.pack.skill_hud(prop_id)
		if info.is_empty():
			return null
		return hud_skin.touch_icon(source.pack, str(info[0]))


	func _element(key: String, u: float, s: Array) -> void:
		var c: Vector2 = s[0]
		var r: float = s[1]
		match key:
			"fire":
				touch_art.draw_fire(self, c, r, u, a)
			"auto":
				touch_art.draw_auto(self, c, r, u, a, false)
			"stick":
				touch_art.draw_stick(self, c, r, u, 0.55 * a, Vector2.ZERO)
			_:
				var ordinal: int = int(key.substr(1)) if key.begins_with("b") else -1
				var color: Color = lq.BUTTONS[ordinal][2] if ordinal >= 0 else Color("c2e2f6")
				draw_circle(c, r, Color(0.04, 0.06, 0.1, 0.75 * a))
				var icon: Texture2D = _skill_texture(ordinal) if ordinal >= 0 else null
				if icon != null:
					draw_colored_polygon(hud_skin.circle_points(c, r * lq.CELL_K), Color(1, 1, 1, a),
						hud_skin.circle_points(Vector2(0.5, 0.5), 0.38), icon)
				else:
					var px: float = clampf(r * 0.42, 8.0, 20.0)
					St2Skin.words(self, GAME_LABEL, NAMES[key], px, Rect2(c - Vector2(r - 2.0 * u, px),
						Vector2(2.0 * r - 4.0 * u, 2.0 * px)), Color(1, 1, 1, maxf(0.5, a)), "c")
				draw_arc(c, r, 0, TAU, 48, Color(color, 0.85 * a), maxf(1.0, 2.0 * u), true)
		if key == pick:
			var ring: float = r + 6.0 * u
			for i in range(0, 24, 2):
				draw_arc(c, ring, TAU * i / 24, TAU * (i + 1) / 24, 6, PICK, maxf(1.0, 3.0 * u), true)


	func _words(value: String, box: Rect2, scale_ui: float, px: float = 16.0,
			align: String = "l", tint: Color = Color.WHITE) -> void:
		St2Skin.words(self, GAME_LABEL, value, px * scale_ui, box, tint, align)


	func _pad_slider(which: String, title: String, box: Rect2, scale_ui: float) -> void:
		var label_w: float = minf(box.size.x * 0.45, 138.0 * scale_ui)
		_words(title, Rect2(box.position, Vector2(label_w, box.size.y)), scale_ui, 15, "l", Color("c2e2f6"))
		var track: Rect2 = Rect2(box.position.x + label_w + 8.0 * scale_ui, box.get_center().y - 4.0 * scale_ui,
			box.size.x - label_w - 60.0 * scale_ui, 8.0 * scale_ui)
		tracks[which] = track
		var ratio: float = float(pads[which]) / 100.0
		Atlas.draw_sprite(self, "settings_track", track)
		if ratio > 0.0:
			Atlas.draw_sprite(self, "settings_track_on", Rect2(track.position, Vector2(track.size.x * ratio, track.size.y)))
		var knob: Vector2 = Vector2(track.position.x + track.size.x * ratio, track.get_center().y)
		Atlas.draw_sprite(self, "settings_thumb", Rect2(knob - Vector2(10, 8) * scale_ui, Vector2(20, 16) * scale_ui))
		_words("%d%%" % int(pads[which]), Rect2(track.end.x + 12.0 * scale_ui, box.position.y,
			38.0 * scale_ui, box.size.y), scale_ui, 14, "r")
		hits.append([Rect2(track.position.x - 8.0 * scale_ui, box.position.y, track.size.x + 16.0 * scale_ui, box.size.y),
			"pad:" + which])


	func _btn(r: Rect2, scale_ui: float, kind: String, value: String, id: String, px: float = 16.0) -> void:
		if kind == "slot" or kind == "selected":
			Atlas.draw_chrome(self, r, 2 if kind == "selected" else 1)
		elif kind == "cell":
			Atlas.draw_sprite(self, "settings_word", r)
		else:
			Atlas.draw_action(self, r, kind == "green")
		_words(value, r.grow(-6.0 * scale_ui), scale_ui, px, "c",
			Color("633612") if kind == "selected" else Color.WHITE)
		hits.append([r, id])


	func _stepper(x: float, y: float, scale_ui: float, title: String, prefix: String, value: float) -> void:
		_words(title, Rect2(x, y, 59.0 * scale_ui, 36.0 * scale_ui), scale_ui, 15, "l", Color("c2e2f6"))
		_btn(Rect2(x + 62.0 * scale_ui, y + 3.0 * scale_ui, 34.0 * scale_ui, 30.0 * scale_ui), scale_ui, "cell", "−", prefix + "-", 18)
		_words("%d%%" % roundi(value * 100.0), Rect2(x + 98.0 * scale_ui, y, 47.0 * scale_ui, 36.0 * scale_ui), scale_ui, 14, "c")
		_btn(Rect2(x + 148.0 * scale_ui, y + 3.0 * scale_ui, 34.0 * scale_ui, 30.0 * scale_ui), scale_ui, "cell", "+", prefix + "+", 18)


	func _bar() -> void:
		hits.clear()
		tracks.clear()
		toolbar_bounds = Rect2()
		var inset: Vector4 = SafeArea.inset(size)
		var safe: Vector2 = size - Vector2(inset.x + inset.z, inset.y + inset.w)
		var quick_space: float = 44.0 * _u()
		var compact: bool = safe.x < safe.y * 1.75
		var scale_ui: float = minf((safe.x - quick_space) / (640.0 if compact else 1210.0), safe.y / 480.0)
		if scale_ui <= 0.0:
			return
		if toolbar_hidden:
			toolbar_bounds = _reveal_area(inset, safe, scale_ui)
			_btn(toolbar_bounds, scale_ui, "slot", "Hiện thanh chỉnh", "toolbar", 14)
			return
		var x: float = inset.x + 12.0 * scale_ui
		var y: float = inset.y + 4.0 * scale_ui
		var wide: float = size.x - x - inset.z - quick_space - 12.0 * scale_ui
		# A full-width toolbar uses one extra row when the viewport is narrow.
		var sliders_below: bool = wide / scale_ui < 1180.0
		var panel_h: float = (182.0 if sliders_below else 142.0) * scale_ui
		var top: Rect2 = Rect2(x, y, wide, panel_h)
		toolbar_bounds = top
		St2Skin.grad(self, top, 8.0 * scale_ui, Color("286eaa"), Color("194d80"), Color("83c7eb"), maxf(1.0, scale_ui))
		Atlas.draw_region(self, Rect2(x, y, wide, 20.0 * scale_ui), Rect2(2, 2, 726, 20))
		Atlas.draw_chrome(self, Rect2(x, y + 20.0 * scale_ui, wide, 25.0 * scale_ui), 0)
		_words("BỐ CỤC CẢM ỨNG", Rect2(x + 145.0 * scale_ui, y + 14.0 * scale_ui,
			wide - 290.0 * scale_ui, 32.0 * scale_ui), scale_ui, 19, "c", Color("f4f8fc"))
		var close: Rect2 = Rect2(top.end.x - 45.0 * scale_ui, y + 12.0 * scale_ui, 32.0 * scale_ui, 32.0 * scale_ui)
		Atlas.draw_sprite(self, "settings_close", close)
		hits.append([close, "exit"])
		_btn(Rect2(x + 12.0 * scale_ui, y + 13.0 * scale_ui, 112.0 * scale_ui, 30.0 * scale_ui),
			scale_ui, "slot", "Ẩn thanh chỉnh", "toolbar", 14)
		var row_y: float = y + 50.0 * scale_ui
		for i in range(SLOTS):
			_btn(Rect2(x + (12.0 + i * 105.0) * scale_ui, row_y, 100.0 * scale_ui, 35.0 * scale_ui),
				scale_ui, "selected" if i == view_slot else "slot", "Bố cục %d" % (i + 1), "slot:%d" % i)
		_btn(Rect2(top.end.x - 216.0 * scale_ui, row_y, 112.0 * scale_ui, 35.0 * scale_ui),
			scale_ui, "slot", "Khôi phục", "reset", 15)
		_btn(Rect2(top.end.x - 99.0 * scale_ui, row_y, 87.0 * scale_ui, 35.0 * scale_ui),
			scale_ui, "green", "Lưu", "save", 16)
		if wide / scale_ui > 780.0:
			_words("Kéo nút để đổi vị trí", Rect2(x + 340.0 * scale_ui, row_y, wide - 576.0 * scale_ui,
				35.0 * scale_ui), scale_ui, 15, "l", Color("c2e2f6"))
		row_y = y + 98.0 * scale_ui
		draw_line(Vector2(x + 12.0 * scale_ui, row_y - 5.0 * scale_ui),
			Vector2(top.end.x - 12.0 * scale_ui, row_y - 5.0 * scale_ui), Color("7bc2e9", 0.5))
		_words(LABEL_OF[pick], Rect2(x + 14.0 * scale_ui, row_y, 153.0 * scale_ui, 36.0 * scale_ui),
			scale_ui, 17, "l", Color("ffe082"))
		var row: Array = drafts[view_slot].get(pick, [Vector2.ZERO, 1.0])
		_stepper(x + 174.0 * scale_ui, row_y, scale_ui, "Cỡ nút", "k", float(row[1]))
		_stepper(x + 369.0 * scale_ui, row_y, scale_ui, "Độ rõ", "a", a)
		var pad_x: float = x + (14.0 if sliders_below else 568.0) * scale_ui
		var pad_y: float = row_y + (40.0 if sliders_below else 0.0) * scale_ui
		var pad_w: float = (top.end.x - 26.0 * scale_ui - pad_x) / 2.0
		_pad_slider("stick", "Vị trí cần lái", Rect2(pad_x, pad_y, pad_w, 36.0 * scale_ui), scale_ui)
		_pad_slider("skill", "Vị trí cụm chiêu", Rect2(pad_x + pad_w + 12.0 * scale_ui, pad_y, pad_w,
			36.0 * scale_ui), scale_ui)
		hits.append([top, "panel"])


	func _reveal_area(inset: Vector4, safe: Vector2, scale_ui: float) -> Rect2:
		var dim: Vector2 = Vector2(134, 35) * scale_ui
		var bounds: Rect2 = Rect2(Vector2(inset.x, inset.y) + Vector2.ONE * 6.0 * scale_ui,
			safe - dim - Vector2.ONE * 12.0 * scale_ui)
		for anchor: Vector2 in [Vector2(0.5, 0), Vector2(0, 0), Vector2(1, 0),
				Vector2(0.5, 0.5), Vector2(0, 0.5), Vector2(1, 0.5)]:
			toolbar_bounds = Rect2(bounds.position + bounds.size * anchor, dim)
			if not KEYS.any(func(key: String) -> bool: return _covered_by_toolbar(shape(key))):
				return toolbar_bounds
		return Rect2(bounds.position + bounds.size * Vector2(0.5, 0), dim)
