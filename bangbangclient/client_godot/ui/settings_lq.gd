extends RefCounted








const Settings = preload("res://settings.gd")
const St2Skin = preload("st2_skin.gd")
const LobbySkins = preload("lobby_skins.gd")
const LobbyBar = preload("lobby_bar.gd")
const LobbyThemes = preload("lobby_themes.gd")
const IslandNoel = preload("island_noel.gd")
const VoiceClient = preload("voice_client.gd")
const PcMouse = preload("pc_mouse.gd")
const TouchGfx = preload("res://battle/touch_gfx.gd")





const Atlas = preload("settings_atlas.gd")

const CONSUMERS: Array[String] = ["res://battle/touch_lq.gd", "res://battle/touch_cam.gd", "res://battle/touch_layout.gd", "res://battle/touch_life.gd", 
	"res://battle/touch_gfx.gd", "res://net/wifi4g.gd", "res://net/net_check.gd", "res://battle/quick_ping.gd"]
const TOUCH_GFX: String = "res://battle/touch_gfx.gd"

const OWN: Array[String] = ["tc_bright", "master_vol"]

const GATED: Array[String] = ["net_wifi_4g", "cam_pan_speed"]

const TABS: Array[String] = ["ctl", "cam", "gfx", "snd", "look", "misc"]
const TAB_NAMES: Dictionary = {"ctl": "ĐIỀU KHIỂN", "cam": "CAMERA", "gfx": "HÌNH ẢNH", "snd": "ÂM THANH", "look": "GIAO DIỆN", "misc": "KHÁC"}



const MI_DIR: String = "res://assets/ui/mobile/"
const MI_NAMES: Array[String] = ["aim_marker", "chat_quick", "exit", "layout_edit", "mic", "mic_off", "preset_newbie", "preset_pro", "recenter", "reset", 
	"scoreboard", "settings", "speaker", "speaker_off", "tab_account", "tab_audio", "tab_camera", "tab_controls", "tab_graphics", "tab_network", 
	"tab_other", "tab_privacy"]
const MI_PRESETS: Dictionary = {"new": "preset_newbie", "pro": "preset_pro"}


const PRESETS: Dictionary = {
	"new": {"tc_cast": "tap", "tc_cancel": "zone", "tc_aim": "strong", "tc_target": "near", "tc_stick": "follow", "tc_sens": 50, "tc_self_hold": true, 
		"tc_mark": true, "tc_fire_move": true}, 
	"pro": {"tc_cast": "drag", "tc_cancel": "range", "tc_aim": "off", "tc_target": "hp_pct", "tc_stick": "fixed", "tc_sens": 65, "tc_self_hold": true, 
		"tc_mark": true, "tc_fire_move": true}, 
}
const PRESET_NAMES: Dictionary = {"new": "Tân thủ", "pro": "Cao thủ"}
const ASK_RESET: String = "Đưa mọi cài đặt trên máy này về mặc định? (Mật mã cấp 2, phím trên máy chủ và tuỳ chọn tài khoản giữ nguyên.)"


const ACCENT: Color = Color("ffb630")
const SOFT: Color = Color("9fc3ea")
const GOOD: Color = Color("7ff179")
const BAD: Color = Color("ff6b5a")


static var force_touch: int = -1

static var force_android: int = -1

static var reads_override: Variant = null
static var _reads: Dictionary = {}
static var _reads_done: bool = false
static var _mi: Dictionary = {}

var tab: String = "ctl"
var classic: String = ""
var _scroll: Dictionary = {}
var keyboard: bool = false
var _stacked: bool = false
var _view: Rect2 = Rect2()
var _k: float = 1.0
var _w: float = 1016.0
var _h: float = 520.0
var _x0: float = 252.0
var _x1: float = 968.0
var _top: float = 112.0
var _safe: Rect2 = Rect2()


static func wanted() -> bool:
	if force_touch >= 0:
		return force_touch == 1
	return TouchGfx.touch_screen()

static func android() -> bool:
	return OS.has_feature("android") if force_android < 0 else force_android == 1


static func mi_tex(name: String, px: float) -> Texture2D:
	var tag: String = "%s_%d" % [name, 64 if px <= 64.0 else 128]
	if not _mi.has(tag):
		var path: String = MI_DIR + tag + ".png"
		_mi[tag] = load(path) as Texture2D if ResourceLoader.exists(path) else null
	return _mi[tag]

static func reset_reads() -> void :
	_reads = {}
	_reads_done = false


static func reads() -> Dictionary:
	if reads_override != null:
		var fake: Dictionary = {}
		for key: Variant in reads_override:
			fake[str(key)] = true
		return fake
	if not _reads_done:
		_reads_done = true
		_reads = {}
		for path: String in CONSUMERS:
			if not ResourceLoader.exists(path):
				continue
			var script: Script = load(path) as Script
			if script == null:
				continue
			for key: Variant in script.get_script_constant_map().get("SETTINGS_READS", []):
				_reads[str(key)] = true
	return _reads


static func live(key: String) -> bool:
	if key in OWN:
		return true
	if key.begins_with("tc_") or key in GATED:
		return reads().has(key)
	return Settings.DEFAULTS.has(key)


static func gfx_weak() -> bool:
	if reads_override != null or not ResourceLoader.exists(TOUCH_GFX):
		return false
	var script: Script = load(TOUCH_GFX) as Script
	if script == null:
		return false
	for method: Dictionary in script.get_script_method_list():
		if str(method.get("name", "")) == "weak":
			return bool(script.call("weak"))
	return false


static func layout_editor() -> Script:
	return tool_script("open_layout_editor")


static func net_check() -> Script:
	return tool_script("open_net_check")


static func quick_chat_editor() -> Script:
	return tool_script("open_quick_chat_editor")


static func tool_script(method: String) -> Script:
	for path: String in CONSUMERS:
		if not ResourceLoader.exists(path):
			continue
		var script: Script = load(path) as Script
		if script == null:
			continue
		for entry: Dictionary in script.get_script_method_list():
			if str(entry.get("name", "")) == method:
				return script
	return null

static func preset_on(name: String) -> bool:
	var keys: Dictionary = PRESETS.get(name, {})
	var any: bool = false
	for key: String in keys:
		if live(key):
			any = true
			if Settings.value(key) != keys[key]:
				return false
	return any

static func apply_preset(name: String) -> void :
	var keys: Dictionary = PRESETS.get(name, {})
	for key: String in keys:
		if live(key):
			Settings.put(key, keys[key], false)
	Settings.save()



func shown(host: Control) -> void :
	classic = ""
	keyboard = false
	tab = "ctl"
	_scroll = {}
	if host.is_visible_in_tree():
		reset_reads()


func tabs(host: Control) -> Array[String]:
	var list: Array[String] = []
	for name: String in TABS:
		if not rows(host, name).is_empty():
			list.append(name)
	return list



func _choice(key: String, label: String, opts: Array, note: String = "") -> Dictionary:
	var items: Array = []
	for pair: Array in opts:
		items.append(["lq:set:%s:%s" % [key, str(pair[0])], str(pair[1]), Settings.value(key) == pair[0]])
	return {"t": "pick", "label": label, "items": items, "note": note, "key": key}

func _toggle(key: String, label: String, note: String = "") -> Dictionary:
	return {"t": "switch", "id": "lq:tog:" + key, "label": label, "on": Settings.on(key), "note": note, "key": key}

func _slider(key: String, label: String, note: String = "") -> Dictionary:
	return {"t": "slide", "key": key, "label": label, "note": note}


const CAST_CELLS: Array = ["Skill Thiên Phú", "Skill đặc tính", "Skill Cuối", "Skill Guild"]


func rows(host: Control, name: String) -> Array:
	var out: Array = []
	var client: Variant = host.client
	var web: bool = OS.has_feature("web")
	match name:
		"ctl":
			var any_preset: bool = PRESETS["new"].keys().any( func(key: String) -> bool: return live(key))
			if any_preset:
				out.append({"t": "sec", "label": "Kiểu điều khiển"})
				out.append({"t": "pick", "label": "Thiết lập nhanh",
					"items": [["lq:preset:new", PRESET_NAMES["new"], preset_on("new"), MI_PRESETS["new"]], ["lq:preset:pro", PRESET_NAMES["pro"], preset_on("pro"), MI_PRESETS["pro"]]]})
			out.append_array(_live([
				_choice("tc_cast", "Cách dùng chiêu", [["drag", "Kéo nhắm"], ["tap", "Chạm nhanh"]], "Áp dụng khi ô chiêu đặt thành Theo chung"),
				_toggle("tc_self_hold", "Giữ chiêu hỗ trợ để dùng lên mình"), 
				_toggle("tc_zone", "Vùng chiêu", "Hiện vùng trúng khi giữ hoặc kéo chiêu"),
				_toggle("tc_pick", "Chọn mục tiêu bằng ảnh", "Giữ chiêu rồi kéo tới ảnh xe để chọn mục tiêu"),
				_choice("tc_cancel", "Huỷ chiêu", [["zone", "Kéo vào ô Huỷ"], ["range", "Kéo ra ngoài vòng"]]), 
				_slider("tc_sens", "Độ nhạy kéo nhắm"), 
				_choice("tc_stick", "Cần lái", [["follow", "Theo ngón"], ["fixed", "Cố định"]]), 
				_choice("tc_aim", "Hỗ trợ ngắm", [["off", "Tắt"], ["light", "Nhẹ"], ["strong", "Mạnh"]]), 
				_choice("tc_target", "Ưu tiên mục tiêu", [["near", "Gần nhất"], ["hp", "Ít máu"], ["hp_pct", "% máu thấp"]]), 
				_choice("tc_pve", "Mục tiêu PvE", [["near", "Gần nhất"], ["boss", "Ưu tiên trùm"]]), 
				_toggle("tc_mark", "Đánh dấu mục tiêu"), 
				_toggle("tc_fire_move", "Vừa bắn vừa chạy"), 
				_toggle("tc_face_keep", "Giữ hướng nòng", "Thả tay nhắm thì nòng giữ hướng cũ; Tắt: nòng quay theo hướng đi"), 
			]))
			var cells: Array = []
			for i in range(CAST_CELLS.size()):
				cells.append(_choice("tc_cast_%d" % i, str(CAST_CELLS[i]), [["auto", "Theo chung"], ["drag", "Kéo"], ["tap", "Chạm"], ["smart", "Thông minh"]], 
					"Thông minh: chạm là tung vào địch trong tầm (theo Ưu tiên mục tiêu); kéo vẫn nhắm tay" if i == 0 else ""))
			cells = _live(cells)
			if not cells.is_empty():
				out.append({"t": "sec", "label": "Chiêu theo từng ô"})
				out.append_array(cells)
			var buttons: Array = _live([
				_slider("tc_btn_scale", "Cỡ nút"), 
				_slider("tc_btn_alpha", "Độ rõ nút"), 
				_slider("tc_pad_skill", "Cụm chiêu cách góc", "Dời cả cụm BẮN, Tự bắn và chiêu ra xa góc phải dưới; nút đã tự kéo đi theo"), 
				_slider("tc_pad_stick", "Nút di chuyển cách góc", "Dời cần di chuyển ra xa góc trái dưới; vùng chạm giãn theo"), 
				_toggle("tc_btn_fade", "Nút tự mờ", "Có xe hoặc dấu chiêu nằm dưới cụm nút thì nút mờ đi để nhìn rõ chỗ đánh"), 
				_choice("tc_layout", "Bố cục nút", [[0, "Bố cục 1"], [1, "Bố cục 2"], [2, "Bố cục 3"]]), 
			])
			if not buttons.is_empty():
				out.append({"t": "sec", "label": "Nút cảm ứng"})
				out.append_array(buttons)
			if layout_editor() != null:
				var shortcut: int = 2 if any_preset else 0
				out.insert(shortcut, {"t": "btn", "id": "lq:layout", "label": "Bố cục cảm ứng", "text": "CHỈNH"})

		"cam":
			out.append_array(_live([

				_choice("tc_pan", "Cách di chuyển camera", [["swipe", "Vuốt màn hình"], ["minimap", "Bản đồ nhỏ"]]), 
				_choice("tc_pan_dir", "Hướng di chuyển camera", [["lq", "Cùng hướng vuốt"], ["grab", "Ngược hướng vuốt"]]), 
				_choice("tc_view", "Tầm nhìn", [["near", "Gần"], ["mid", "Vừa"], ["far", "Xa"]]), 
				_choice("tc_return", "Tự động đưa camera về tank", [[100, "0,1 giây"], [500, "0,5 giây"], [1500, "1,5 giây"], [3000, "3 giây"], [0, "Tắt"]], 
					"Tính từ lúc thả tay. Tắt: chạm đúp vào sân để đưa camera về"), 
				_choice("tc_smooth", "Độ mượt camera", [["off", "Tắt"], ["low", "Nhẹ"], ["mid", "Vừa"], ["high", "Cao"]], 
					"Camera trôi theo xe mềm hơn; Tắt: dính chặt vào xe"), 
				_slider("cam_pan_speed", "Tốc độ di chuyển camera"), 
				_toggle("tc_frame", "Hiển thị khung camera trên bản đồ nhỏ"), 
				_toggle("tc_mapfollow", "Chạm bản đồ nhỏ để di chuyển camera"), 
				_toggle("tc_edge", "Camera vượt mép bản đồ", "Xe sát mép thì camera ra ngoài biên một ít để nút không che chỗ đánh"), 
			]))
			if PcMouse.app():
				out.append(_toggle(PcMouse.KEY, "Giữ chuột trong cửa sổ khi vào trận", "Lia camera sát mép không trượt sang màn hình khác"))
		"gfx":
			out.append({"t": "sec", "label": "Hình ảnh"})
			if live("tc_gfx"):
				out.append(_choice("tc_gfx", "Chất lượng hiệu ứng", [["low", "Thấp"], ["mid", "Vừa"], ["high", "Cao"]], 
					"Thấp: bớt bóng xe, khói, xác, nổ phụ, rung — đạn, đòn và vùng chiêu luôn hiện"))
			else:
				var grade: String = host._grade()
				out.append({"t": "pick", "label": "Chất lượng hiệu ứng", "note": "Thấp: tắt phim chiêu, tên chiêu", 
					"items": [["q:low", "Thấp", grade == "low"], ["q:mid", "Vừa", grade == "mid"], ["q:high", "Cao", grade == "high"]]})
			if web:
				out.append(_choice("quality", "Độ phân giải", [[0, "Tự động"], [1, "Cao"], [2, "Thấp"]], "Tự động: tự hạ độ nét khi máy chậm"))
			if live("tc_fps"):
				out.append(_choice("tc_fps", "Mức mượt (FPS)", [[30, "30"], [60, "60"], [90, "90"], [0, "Tối đa"]], 
					"Máy bạn nên chọn 30" if gfx_weak() else "30: mát máy, đỡ tốn pin; 90 / Tối đa: nóng máy, tốn pin"))
			else:
				var cap: int = int(Settings.value("fps_cap"))
				var caps: Array = [[30, "30"], [60, "60"], [0, "Tối đa"]]
				if not cap in [30, 60, 0]:
					caps.insert(2, [cap, str(cap)])
				out.append(_choice("fps_cap", "Mức mượt (FPS)", caps, "30: mát máy, đỡ tốn pin"))
			if live("tc_eco"):
				out.append(_toggle("tc_eco", "Tiết kiệm pin", "30 FPS, độ nét thấp hơn chút, bớt hiệu ứng hoà trộn — máy mát, pin lâu hơn"))
			out.append({"t": "switch", "id": "cb:fps", "label": "Hiện FPS và ping", "on": Settings.on("fps")})
			out.append(_slider("tc_bright", "Độ sáng màn hình"))
			if live("tc_outline"):
				out.append(_toggle("tc_outline", "Viền nhân vật", "Viền tối quanh xe giúp dễ nhìn"))
			if web:
				out.append({"t": "switch", "id": "full", "label": "Toàn màn hình", "on": host._full()})
			out.append({"t": "sec", "label": "Trong trận"})
			out.append({"t": "switch", "id": "cb:skill_fx", "label": "Hiệu ứng chiêu", "on": Settings.on("skill_fx"), "note": "Phim nổ, chớp nòng, rung màn"})
			out.append({"t": "switch", "id": "cb:skill_name", "label": "Tên chiêu", "on": Settings.on("skill_name")})
			out.append({"t": "switch", "id": "cb:numbers", "label": "Số sát thương", "on": Settings.on("numbers")})
		"snd":
			out.append(_slider("master_vol", "Âm lượng tổng"))
			out.append({"t": "switch", "id": "cb:music", "label": "Nhạc nền", "on": Settings.on("music")})
			out.append(_slider("music_vol", "Âm lượng nhạc"))
			out.append({"t": "switch", "id": "cb:sfx", "label": "Âm thanh hiệu ứng", "on": Settings.on("sfx")})
			out.append(_slider("sfx_vol", "Âm lượng hiệu ứng"))
			out.append({"t": "switch", "id": "cb:voice", "label": "Giọng báo hạ gục", "on": Settings.on("voice"), "note": "First Blood, Double Kill…"})
			if not (OS.has_feature("web_ios") or OS.has_feature("ios")) and live("tc_vibrate"):
				out.append(_toggle("tc_vibrate", "Rung", "Khi trúng đòn, hạ gục, chiêu hồi xong"))
			out.append({"t": "sec", "label": "Thoại", "icon": "mic"})
			if android():
				out.append({"t": "info", "label": "Thoại trong phòng", "text": "Chưa có trên app", "note": "Dùng bản web để nói chuyện", "color": SOFT})
			else:
				var voice: Variant = VoiceClient.shared()
				var spk: String = str(voice.speaker)
				out.append({"t": "pick", "label": "Loa thoại", "items": [["lq:spk:all", "Tất cả", spk == "all"], ["lq:spk:room", "Đội", spk == "room"], 
					["lq:spk:off", "Tắt", spk == "off"]]})
				out.append(_slider("voice_play_vol", "Âm lượng nghe"))
				var mode: String = str(Settings.value("mic_mode"))
				out.append({"t": "pick", "label": "Micro", "items": [["mic:mode:off", "Tắt", mode == "off"], ["mic:mode:ptt", "Giữ để nói", mode == "ptt"], 
					["mic:mode:open", "Mở liên tục", mode == "open"]]})
				out.append({"t": "switch", "id": "mic:mute", "label": "Tắt tiếng micro", "on": Settings.on("mic_mute")})
				out.append(_slider("mic_gain", "Âm lượng micro"))
				var ns: int = int(Settings.value("mic_ns"))
				out.append({"t": "pick", "label": "Chống ồn", "items": [["mic:ns:0", "Tắt", ns == 0], ["mic:ns:1", "Cơ bản", ns == 1], ["mic:ns:2", "Nâng cao", ns == 2]]})
				out.append({"t": "switch", "id": "mic:ec", "label": "Khử tiếng vọng", "on": Settings.on("mic_ec")})
				out.append({"t": "switch", "id": "mic:agc", "label": "Tự cân âm lượng micro", "on": Settings.on("mic_agc")})
				out.append({"t": "switch", "id": "mic:auto", "label": "Ngưỡng nhận giọng tự động", "on": Settings.on("mic_gate_auto")})
				out.append(_slider("mic_gate", "Ngưỡng nhận giọng", "Mở liên tục: dưới ngưỡng thì không gửi"))
				out.append({"t": "btn", "id": "lq:classic:mic", "label": "Chọn micro, nghe thử", "text": "MỞ"})
			out.append({"t": "btn", "id": "lq:reset:sound", "label": "Âm thanh về mặc định", "text": "ĐẶT LẠI", "icon": "reset"})
		"look":
			var theme: Dictionary = LobbyThemes.current()
			var noel: bool = str(theme.get("event", "")) != "noel" or (IslandNoel.NOEL_TEST or IslandNoel.in_season(IslandNoel.now()) if IslandNoel.force_season < 0 else IslandNoel.force_season == 1)
			out.append({"t": "sec", "label": "Sảnh"})
			var style: String = LobbyBar.current()
			var bars: Array = []
			for entry: Dictionary in LobbySkins.entries():
				bars.append(["look:bar:" + str(entry["id"]), LobbySkins.name_of(entry), str(entry["id"]) == style])
			if bars.size() > 1:
				out.append({"t": "pick", "label": "Thanh nút sảnh", "items": bars})
			var themes: Array = []
			for entry: Dictionary in LobbyThemes.entries():
				themes.append(["look:theme:" + str(entry["id"]), str(entry.get("name", entry["id"])), str(entry["id"]) == str(theme.get("id", ""))])
			if themes.size() > 1:
				out.append({"t": "pick", "label": "Chủ đề sảnh", "items": themes})
			if noel and LobbyThemes.supports(theme, "day_night"):
				var dn: String = str(Settings.value("lobby_daynight"))
				out.append({"t": "pick", "label": "Ngày / đêm", "note": "Tự động theo giờ", 
					"items": [["look:dn:auto", "Tự động", dn == "auto"], ["look:dn:day", "Ngày", dn == "day"], ["look:dn:night", "Đêm", dn == "night"]]})
			if noel and LobbyThemes.supports(theme, "fx"):
				out.append({"t": "switch", "id": "look:fx", "label": "Hiệu ứng sảnh", "on": Settings.on("lobby_fx")})
			out.append({"t": "btn", "id": "lq:classic:look", "label": "Nền khung chat", "text": "CHỈNH"})
			var hud: Array = _live([
				_choice("tc_mm_side", "Bản đồ nhỏ", [["left", "Bên trái"], ["right", "Bên phải"]]), 
				_slider("tc_mm_scale", "Cỡ bản đồ nhỏ"), 
				_toggle("tc_target_info", "Thông tin mục tiêu"), 
				_toggle("tc_tips", "Gợi ý trong trận"), 
				_toggle("tc_chat", "Khung chat trong trận"), 
				_toggle("tc_ping_mute", "Hạn chế ping", "Ẩn ping và chat lẹ của người khác"), 
			])
			if live("tc_qc") and quick_chat_editor() != null:
				hud.append({"t": "btn", "id": "lq:qc", "label": "Chat lẹ", "text": "SỬA", "note": "8 câu gửi đồng đội bằng một chạm", "icon": "chat_quick"})
			if not hud.is_empty():
				out.append({"t": "sec", "label": "Trong trận"})
				out.append_array(hud)
		"misc":
			out.append({"t": "sec", "label": "Bảo mật", "icon": "tab_privacy"})
			var has: bool = client != null and bool(client.pwd_has)
			var locked: bool = has and bool(client.pwd_lock)
			out.append({"t": "btn", "id": "todo:pwd", "label": "Mật mã cấp 2", "note": "Chưa đặt" if not has else ("Đang khóa" if locked else "Đã mở khóa"), 
				"text": "ĐẶT" if not has else ("MỞ KHÓA" if locked else "KHÓA LẠI")})
			out.append({"t": "sec", "label": "Riêng tư", "icon": "tab_account"})
			out.append({"t": "switch", "id": "todo:revive", "label": "Mua hồi sinh không cần hỏi", "on": host._flag_on("revive")})
			out.append({"t": "switch", "id": "todo:fight", "label": "Chặn lời mời thi đấu từ người lạ", "on": host._flag_on("fight")})
			out.append({"t": "switch", "id": "todo:guild", "label": "Chặn lời mời vào Guild từ người lạ", "on": host._flag_on("guild"), 
				"note": "Lưu theo tài khoản"})
			out.append({"t": "sec", "label": "Mạng", "icon": "tab_network"})
			if android() and live("net_wifi_4g"):
				out.append(_toggle("net_wifi_4g", "Mạng: Wi-Fi + 4G", "Dùng dữ liệu di động khi Wi-Fi yếu/mất"))
			var ms: int = int(client.latency_ms) if client != null else -1
			if net_check() != null:
				out.append({"t": "btn", "id": "lq:netcheck", "label": "Kiểm tra mạng", "text": "KIỂM TRA", "note": net_text(ms)})
			else:
				out.append({"t": "info", "label": "Kiểm tra mạng", "text": net_text(ms), "color": net_color(ms), "note": "Đo liên tục với máy chủ"})
			out.append({"t": "sec", "label": "Khác", "icon": "tab_other"})
			out.append({"t": "btn", "id": "lq:classic:keys", "label": "Bảng cài đặt đầy đủ", "text": "MỞ", "note": "Bảng như bản máy tính"})
			out.append({"t": "btn", "id": "lq:reset_all", "label": "Khôi phục cài đặt máy", "text": "ĐẶT LẠI", "icon": "reset"})
	return out

func _live(list: Array) -> Array:
	return list.filter( func(row: Dictionary) -> bool: return live(str(row.get("key", ""))))

static func net_text(ms: int) -> String:
	if ms < 0:
		return "Đang đo…"
	return "%d ms · %s" % [ms, "Tốt" if ms < 100 else ("Khá" if ms < 200 else "Chậm")]

static func net_color(ms: int) -> Color:
	if ms < 0:
		return SOFT
	return GOOD if ms < 100 else (ACCENT if ms < 200 else BAD)

func _metrics(host: Control) -> void:
	_safe = host._safe_bounds()
	_stacked = _safe.size.x < _safe.size.y * 1.45
	_w = 530.0 if _stacked else 1016.0
	_h = clampf(_w * _safe.size.y / maxf(_safe.size.x, 1.0), 620.0, 980.0) if _stacked else 520.0
	_k = minf(_safe.size.x / (_w + 16.0), _safe.size.y / (_h + 16.0))
	_x0 = 32.0 if _stacked else 252.0
	_x1 = _w - 48.0
	_top = (207.0 if _stacked else 112.0) if tab == "ctl" else (167.0 if _stacked else 79.0)


func paint(host: Control) -> void:
	var list: Array[String] = tabs(host)
	if not tab in list:
		tab = list[0] if not list.is_empty() else "ctl"
	var scale_before: float = host._f
	_metrics(host)
	if _k <= 0.0:
		return
	host._f = _k
	host._o = _safe.get_center() / _k - Vector2(_w, _h) / 2.0
	_view = host._rr(_x0, _top, _w - 32.0 - _x0, _h - 68.0 - _top)
	host.draw_rect(Rect2(Vector2.ZERO, host.size), Color(0, 0, 0, 0.35))
	host._hit("shade", Rect2(Vector2.ZERO, host.size), false)
	host._paint_frame(Vector2(_w, _h), 36.0, _stacked)
	for i in list.size():
		var name: String = list[i]
		var active: bool = name == tab
		var step: float = (_w - 64.0) / 3.0
		var r: Rect2 = Rect2(32 + (i % 3) * step, 62 + floori(i / 3.0) * 48, step - 8.0, 43) if _stacked 			else Rect2(25, 82 + i * 55, 188 if active else 169, 45)
		host._native_tab("lq:tab:" + name, str(TAB_NAMES[name]), r, active)
	var account: String = str(host.client.account.get("username", "")) if host.client != null else ""
	if not account.is_empty():
		_words(host, "Tài khoản: " + account, Rect2(34, _h - 55, _w - 248, 36), 16, Color("285679"))
	host._paint_footer_action(_w - 183, _h - 54, 148, 37, true)
	if tab == "ctl":
		_paint_input_tabs(host)
	if tab == "ctl" and keyboard:
		_paint_keyboard(host)
	else:
		_paint_rows(host, rows(host, tab))
	host._f = scale_before


func _words(host: Control, value: String, box: Rect2, px: float, tint: Color = Color.WHITE, align: String = "l", title: bool = false) -> void:
	St2Skin.words(host, host.GAME_LABEL if title else host.ARIAL_BOLD, value, px * _k,
		host._rr(box.position.x, box.position.y, box.size.x, box.size.y), tint, align)


func _paint_input_tabs(host: Control) -> void:
	for i in 2:
		var id: String = "lq:input:" + ("touch" if i == 0 else "keys")
		var r: Rect2 = Rect2(_x0 + i * 124, _top - 36, 116, 32)
		var active: bool = keyboard == (i == 1)
		_words(host, "Cảm ứng" if i == 0 else "Bàn phím", r, 19,
			Color("ffe274") if active else Color("c2e2f6"), "c", true)
		if active:
			host.draw_rect(host._rr(r.position.x, r.end.y - 2, r.size.x, 2), Color("ffcf55"))
		host._hit(id, host._rr(r.position.x, r.position.y, r.size.x, r.size.y), false)
	if keyboard:
		host._atlas_button("reset:keys", "settings_reset", _x1 - 102, _top - 37, 102, 34)
	host._rule(_x0, _x1, _top - 3)


func _paint_keyboard(host: Control) -> void:
	var keys: Dictionary = host._current()
	var combat: Array = [{"t": "sec", "label": "Chiến đấu", "smart_heading": true}]
	var utility: Array = [{"t": "sec", "label": "Tiện ích"}]
	for i in host.Client.KEY_DEFAULT.size():
		var action: int = host.Client.KEY_DEFAULT[i]
		var row: Dictionary = _binding(host, keys, action, host.ROW_NAMES[i])
		if i < host.SMART.size():
			var slot: int = int(host.SMART[i][0])
			row["smart"] = slot
			row["on"] = host.client != null and host.client.smart_slot(slot)
		if i < 6:
			combat.append(row)
		else:
			utility.append(row)
	combat.append({"t": "bulk"})
	combat.append(_slider("cursor_size", "Cỡ chuột"))
	for i in host.CAMERA.size():
		utility.append(_binding(host, keys, host.CAMERA[i], host.CAMERA_NAMES[i]))
	if not host._mobile:
		var ptt: int = int(Settings.value("mic_ptt_key"))
		utility.append({"t": "binding", "id": "key:ptt", "label": host.PTT_NAME, "text": host.ptt_name(ptt),
			"warn": not host.ptt_block(host.ptt_flash(ptt), keys).is_empty()})
	if _stacked:
		_paint_rows(host, combat + utility)
	else:
		var combined: Array = []
		for i in maxi(combat.size(), utility.size()):
			combined.append({"t": "columns", "left": combat[i] if i < combat.size() else {},
				"right": utility[i] if i < utility.size() else {}})
		_paint_rows(host, combined)


func _binding(host: Control, keys: Dictionary, action: int, label: String) -> Dictionary:
	var code: int = int(keys.get(action, 0))
	return {"t": "binding", "id": "key:%d" % action, "label": label, "text": host.key_name(code), "warn": code == 0}


func _scroll_id() -> String:
	return "keyboard" if tab == "ctl" and keyboard else tab


func _paint_rows(host: Control, list: Array) -> void:
	# Only draw complete rows so text and hit targets cannot spill into the frame.
	var view_h: float = _view.size.y / _k
	var edges: Array[float] = [0.0]
	for row: Dictionary in list:
		edges.append(edges[-1] + _row_h(row))
	var last: int = maxi(0, list.size() - 1)
	while last > 0 and edges[-1] - edges[last - 1] <= view_h:
		last -= 1
	var key: String = _scroll_id()
	var off: float = clampf(float(_scroll.get(key, 0.0)), 0.0, edges[last])
	_scroll[key] = off
	var first: int = mini(last, maxi(0, edges.bsearch(off, false) - 1))
	for i in range(first, list.size()):
		var y: float = _top + edges[i] - edges[first]
		var h: float = edges[i + 1] - edges[i]
		if y + h > _top + view_h:
			break
		_paint_row(host, list[i], Rect2(_x0, y, _x1 - _x0, h))
	if last > 0:
		var bar_h: float = maxf(28.0, view_h * view_h / edges[-1])
		var bar_y: float = _top + (view_h - bar_h) * off / edges[last]
		host.draw_rect(host._rr(_x1 + 7.0, bar_y, 3, bar_h), Color("83c3e9", 0.8))


func _row_h(row: Dictionary) -> float:
	match str(row.get("t", "")):
		"sec":
			return 33.0
		"columns":
			return maxf(_row_h(row["left"]), _row_h(row["right"]))
		"bulk", "binding":
			return 42.0
		"pick":
			if (row["items"] as Array).size() > 4:
				return 45.0 + 39.0 * ceilf((row["items"] as Array).size() / 4.0)
	if not str(row.get("note", "")).is_empty():
		return 61.0
	return 43.0 if not row.is_empty() else 0.0


func _paint_row(host: Control, row: Dictionary, r: Rect2) -> void:
	var kind: String = str(row.get("t", ""))
	if kind.is_empty():
		return
	if kind == "columns":
		var half: float = (r.size.x - 26.0) / 2.0
		_paint_row(host, row["left"], Rect2(r.position, Vector2(half, r.size.y)))
		_paint_row(host, row["right"], Rect2(r.position + Vector2(half + 26.0, 0), Vector2(half, r.size.y)))
		return
	if kind == "bulk":
		var w: float = (r.size.x - 8.0) / 2.0
		host._atlas_button("common", "settings_common", r.position.x, r.position.y + 5, w, 32)
		host._atlas_button("intelligent", "settings_intelligent", r.position.x + w + 8, r.position.y + 5, w, 32)
		return
	var note: String = str(row.get("note", ""))
	var title: String = str(row["label"])
	if kind == "sec":
		_words(host, title, r.grow_individual(0, 0, -105, 0) if row.has("smart_heading") else r, 18, Color.WHITE, "l", true)
		if row.has("smart_heading"):
			_words(host, "Thông minh", Rect2(r.end.x - 100, r.position.y, 100, r.size.y), 13, Color("c2e2f6"), "r")
		host._rule(r.position.x, r.end.x, r.end.y)
		return
	var items: Array = row.get("items", [])
	var stacked: bool = items.size() > 4
	var control_w: float = minf(392.0, r.size.x * 0.58)
	var used: float = float({"btn": 138.0, "switch": 44.0, "binding": 150.0}.get(kind, control_w))
	var y: float = r.position.y + (21.0 if not note.is_empty() or stacked else r.size.y / 2.0)
	_words(host, title, Rect2(r.position.x, y - 16, r.size.x - (0.0 if stacked else used + 12.0), 32), 16)
	if not note.is_empty():
		_words(host, note, Rect2(r.position.x, r.end.y - 25, r.size.x, 22), 12, Color("c2e2f6"))
	var right: float = r.end.x - 2.0
	match kind:
		"pick":
			var columns: int = mini(4, items.size())
			var step: float = (r.size.x if stacked else control_w) / maxi(1, columns)
			for i in items.size():
				var item: Array = items[i]
				var x: float = (r.position.x if stacked else right - control_w) + (i % columns) * step
				var top: float = r.position.y + 39.0 + floori(i / float(columns)) * 39.0 if stacked else y - 17.0
				_action(host, str(item[0]), str(item[1]), Rect2(x + 2, top, step - 4, 34), bool(item[2]))
		"switch":
			var id: String = str(row["id"])
			var art: String = "settings_cb_on" if bool(row["on"]) else "settings_cb"
			host._fblit(art, host._o + Vector2(right - 31, y - 14), 28, 28, host._glow(id))
			host._hit(id, host._rr(r.position.x, r.position.y + 1, r.size.x, r.size.y - 2), false)
		"slide":
			var key: String = str(row["key"])
			host._track(key, right - control_w + 8, y - 4, control_w - 75, 8, 19)
			_words(host, host._level_text(key), Rect2(right - 58, y - 14, 58, 28), 14, Color.WHITE, "r")
		"btn":
			if str(row.get("kind", "")) == "red":
				host._btn(str(row["id"]), right - 134, y - 17, 134, 34, "red", str(row["text"]), 15, true, true)
			else:
				_action(host, str(row["id"]), str(row["text"]), Rect2(right - 134, y - 17, 134, 34))
		"info":
			_words(host, str(row["text"]), Rect2(right - used, y - 15, used, 30), 15, row.get("color", Color.WHITE), "r")
		"binding":
			host._keycell(str(row["id"]), right - 148, y - 16, 98, 32, str(row["text"]), bool(row["warn"]), true)
			if row.has("smart"):
				host._check("smart:%d" % int(row["smart"]), bool(row["on"]), right - 32, y - 13, true, 26)
	host._rule(r.position.x, r.end.x, r.end.y)


func _action(host: Control, id: String, title: String, r: Rect2, selected: bool = false) -> void:
	var hit: Rect2 = host._rr(r.position.x, r.position.y, r.size.x, r.size.y)
	Atlas.draw_action(host, hit, selected)
	if host._press == id:
		host.draw_rect(hit.grow(-3.0 * _k), Color(0, 0, 0, 0.16))
	host._outlined(title, r.position.x + 5.0, r.position.y, r.size.x - 10.0, r.size.y, 15,
		Color.WHITE, Color("4d6c26") if selected else Color("224f7a"))
	host._hit(id, hit, false)


func activate(host: Control, id: String) -> bool:
	if not classic.is_empty():
		if id in ["close", "ok", "lq:back"]:
			back(host)
			return true
		return false
	if not id.begins_with("lq:"):
		return false
	var rest: String = id.substr(3)
	if rest.begins_with("tab:") or rest.begins_with("input:"):
		if rest == "tab:" + tab or (rest.begins_with("input:") and keyboard == (rest == "input:keys")):
			return true
		if tab == "ctl" and keyboard and not host.missing(host._current()).is_empty():
			host._ask_tab = rest
			host._open_ask("lq_nav", host.ASK_UNSET)
		else:
			finish_nav(host, rest)
	elif rest.begins_with("set:"):
		var parts: PackedStringArray = rest.substr(4).split(":", true, 1)
		if parts.size() == 2 and Settings.DEFAULTS.has(parts[0]):
			var base: Variant = Settings.DEFAULTS[parts[0]]
			Settings.put(parts[0], int(parts[1]) if base is int else parts[1])
	elif rest.begins_with("tog:"):
		var key: String = rest.substr(4)
		if Settings.DEFAULTS.has(key):
			Settings.put(key, not Settings.on(key))
	elif rest.begins_with("preset:"):
		apply_preset(rest.substr(7))
	elif rest.begins_with("spk:"):
		VoiceClient.shared().set_speaker(rest.substr(4))
	elif rest.begins_with("classic:"):
		classic = rest.substr(8)
		host._set_tab(classic if classic in host.TABS else "keys")
	elif rest == "layout":
		var script: Script = layout_editor()
		if script != null:
			script.call("open_layout_editor", host)
	elif rest == "netcheck":
		var net: Script = net_check()
		if net != null:
			net.call("open_net_check", host)
	elif rest == "qc":
		var qc: Script = quick_chat_editor()
		if qc != null:
			qc.call("open_quick_chat_editor", host)
	elif rest == "reset:sound":
		host._activate("reset:sound")
		Settings.put("master_vol", Settings.DEFAULTS["master_vol"], false)
		Settings.put("tc_vibrate", Settings.DEFAULTS["tc_vibrate"])
	elif rest == "reset_all":
		host._open_ask("lq_reset", ASK_RESET)
	return true


func finish_nav(host: Control, destination: String) -> void:
	host._commit_keys()
	if destination.begins_with("input:"):
		keyboard = destination == "input:keys"
	elif destination.substr(4) in TABS:
		tab = destination.substr(4)


func back(host: Control) -> void:
	if not host.missing(host._current()).is_empty():
		host._open_ask("lq_back", host.ASK_UNSET)
		return
	finish_back(host)


func finish_back(host: Control) -> void:
	host._commit_keys()
	host._set_tab("keys")
	classic = ""


func drag(host: Control, moved: Vector2, from: Vector2) -> void:
	if not host._sliding.is_empty() or not host._ask.is_empty() or host._capture != 0 or _k <= 0.0:
		return
	if _view.has_point(from):
		var key: String = _scroll_id()
		_scroll[key] = float(_scroll.get(key, 0.0)) - moved.y / _k


func wheel(step: int, at: Vector2) -> void:
	if _view.has_point(at):
		var key: String = _scroll_id()
		_scroll[key] = maxf(0.0, float(_scroll.get(key, 0.0)) + 60.0 * step)
