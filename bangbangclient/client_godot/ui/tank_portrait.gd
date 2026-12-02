extends RefCounted













const BOX: float = 200.0
const FIT: float = 172.0
const BOTTOM: Vector2 = Vector2(100, 146)
const SURFACE: Vector2 = Vector2(100, 120)
const MASTER_ITEM: int = 7003002
const MASTER_LEVEL: int = 6
const FPS: float = 24.0



static func halo_item(known: Dictionary, worn: int, level: int) -> int:
	if worn > 0 and known.has(str(worn)):
		return worn
	return MASTER_ITEM if level >= MASTER_LEVEL and known.has(str(MASTER_ITEM)) else 0


static func level_fx_tier(level: int) -> int:
	if level < 11:
		return 0
	return 6 if level >= 36 else (5 if level >= 31 else (4 if level >= 26 else (3 if level >= 21 else (2 if level >= 16 else 1))))


static func level_fx(canvas: CanvasItem, pack, level: int, at: Vector2, wide: float, f: float, time: float) -> void :
	var tier: int = level_fx_tier(level)
	if pack == null or pack.state != "ready" or tier == 0:
		return
	var anim: Dictionary = pack.effect("ui/level_effect%d" % tier)
	if anim.is_empty():
		return
	var stage: Array = anim.data.get("stage", [80, 40])
	_layer(canvas, anim, at * f, wide / maxf(1.0, float(stage[0])) * f, time)


static func frame_at(count: int, time: float) -> int:
	return int(time * FPS) % maxi(1, count)









static func draw(canvas: CanvasItem, pack, face: String, item: int, center: Vector2, zoom: float, time: float, folder: String = "l/t", fetch: bool = true, clip: Rect2 = Rect2(), grow: float = 1.0, still: Texture2D = null, mask: PackedVector2Array = PackedVector2Array()) -> bool:
	if face.is_empty():
		return false
	var origin: Vector2 = center - Vector2(BOX, BOX) * 0.5 * zoom
	var keys: Array = pack.halo_ui(item) if item > 0 else []
	var ring: float = zoom * (float(keys[2]) if keys.size() > 2 else 1.0)
	var film: Array = movie(pack.garage, face)
	var part: Dictionary = {}
	if not film.is_empty() and still == null:
		part = pack.effect(str(film[0])) if fetch else pack.effect_cached(str(film[0]))
	var picture: Texture2D = null
	if part.is_empty():
		picture = still if still != null else pack.picture("%s/%s.webp" % [folder, face])
	var drawn: bool = not part.is_empty() or picture != null
	if not drawn:
		return false
	if keys.size() >= 2:
		_layer(canvas, pack.effect(str(keys[0])), origin + BOTTOM * zoom, ring, time, clip, mask)
	if not part.is_empty():
		var place: Dictionary = movie_placement(part, center, zoom, grow, film)
		_layer(canvas, part, place.at, place.scale, time, clip, mask)
	elif picture != null:
		var spot: Rect2 = still_rect(film, origin, zoom, side(pack.garage, face) if folder == "l/t" else BOX, picture.get_size())

		if grow != 1.0:
			spot = Rect2(center + (spot.position - center) * grow, spot.size * grow)
		if not mask.is_empty():
			_cut(canvas, picture, spot, Rect2(Vector2.ZERO, picture.get_size()), clip, mask)
		elif not clip.has_area():
			canvas.draw_texture_rect(picture, spot, false)
		else:
			_cut(canvas, picture, spot, Rect2(Vector2.ZERO, picture.get_size()), clip)
	if keys.size() >= 2:
		_layer(canvas, pack.effect(str(keys[1])), origin + SURFACE * zoom, ring, time, clip, mask)
	return true


static func pending(pack, face: String, folder: String = "l/t") -> bool:
	if pack == null or pack.state != "ready" or face.is_empty():
		return false
	return not pack.picture_failed("%s/%s.webp" % [folder, face])


static func movie(garage: Dictionary, face: String) -> Array:
	var row: Variant = garage.get("swf", {}).get(face, [])
	return row if row is Array and row.size() >= 4 and not str(row[0]).is_empty() else []






static func _film_bounds(film: Array) -> Rect2:
	if film.size() >= 5 and film[4] is Array:
		var r: Array = film[4]
		if r.size() >= 4 and float(r[2]) > 0.0 and float(r[3]) > 0.0:
			return Rect2(float(r[0]), float(r[1]), float(r[2]), float(r[3]))
	return Rect2()


static func movie_placement(part: Dictionary, center: Vector2, zoom: float, grow: float = 1.0, film: Array = []) -> Dictionary:
	var bounds: Rect2 = _film_bounds(film)
	var tight: bool = bounds.has_area()
	if not tight:
		bounds = _part_bounds(part)
	var target: float = FIT if tight else BOX
	var shrink: float = minf(1.2 if tight else 1.0, target / maxf(bounds.size.x, bounds.size.y))
	var scale: float = zoom * shrink * grow
	return {"at": center - bounds.get_center() * scale, "scale": scale, "bounds": bounds}


static func side(garage: Dictionary, face: String) -> float:
	return float(garage.get("sides", {}).get(face, BOX))



static func _part_bounds(part: Dictionary) -> Rect2:
	if part.has("_bounds"):
		return part["_bounds"]
	var frames: Array = part.get("data", {}).get("frames", [])
	if frames.is_empty():
		return Rect2(0, 0, BOX, BOX)
	var min_x: float = INF
	var min_y: float = INF
	var max_x: float = -INF
	var max_y: float = -INF
	for frame: Variant in frames:
		if not frame is Dictionary:
			continue
		var r: Array = frame.get("rect", [])
		var p: Array = frame.get("pivot", [])
		if r.size() < 4 or p.size() < 2:
			continue
		var w: float = float(r[2])
		var h: float = float(r[3])
		if w <= 0.0 or h <= 0.0:
			continue
		var x0: float = -float(p[0])
		var y0: float = -float(p[1])
		min_x = minf(min_x, x0)
		min_y = minf(min_y, y0)
		max_x = maxf(max_x, x0 + w)
		max_y = maxf(max_y, y0 + h)
	var bounds: Rect2 = Rect2(min_x, min_y, maxf(1.0, max_x - min_x), maxf(1.0, max_y - min_y)) if min_x < INF else Rect2(0, 0, BOX, BOX)
	part["_bounds"] = bounds
	return bounds


static func still_rect(film: Array, origin: Vector2, zoom: float, edge: float = BOX, tex_size: Vector2 = Vector2.ZERO) -> Rect2:
	if tex_size.x > 0.0 and tex_size.y > 0.0:
		var k: float = minf(1.0, BOX / maxf(tex_size.x, tex_size.y))
		var size: Vector2 = tex_size * k * zoom
		var center: Vector2 = origin + Vector2(BOX, BOX) * 0.5 * zoom
		return Rect2(center - size * 0.5, size)
	var span: float = minf(BOX, edge)
	if not film.is_empty() and film.size() >= 4:
		var fw: float = maxf(BOX, maxf(float(film[1]), float(film[2])))
		span = minf(BOX, maxf(BOX, float(film[3])) * (BOX / fw))
	return Rect2(origin + Vector2(BOX - span, BOX - span) * 0.5 * zoom, Vector2(span, span) * zoom)


static func hexagon(c: Vector2, r: float) -> PackedVector2Array:
	var points: PackedVector2Array = PackedVector2Array()
	for i in range(6):
		points.append(c + Vector2.UP.rotated(TAU / 6.0 * i) * r)
	return points



static func ring(canvas: CanvasItem, pack, item: int, at: Vector2, zoom: float, time: float, layers: int = 0) -> bool:
	var keys: Array = pack.halo_ui(item) if item > 0 else []
	if keys.size() < 2:
		return false
	var scale: float = zoom * (float(keys[2]) if keys.size() > 2 else 1.0)
	if layers != 2:
		_layer(canvas, pack.effect(str(keys[0])), at, scale, time)
	if layers != 1:
		_layer(canvas, pack.effect(str(keys[1])), at + (SURFACE - BOTTOM) * zoom, scale, time)
	return true



static func _cut(canvas: CanvasItem, page: Texture2D, spot: Rect2, from: Rect2, clip: Rect2, mask: PackedVector2Array = PackedVector2Array()) -> void :
	if not mask.is_empty():
		if not spot.has_area():
			return
		var quad: PackedVector2Array = PackedVector2Array([spot.position, Vector2(spot.end.x, spot.position.y), spot.end, Vector2(spot.position.x, spot.end.y)])
		var ratio: Vector2 = from.size / spot.size
		var page_size: Vector2 = page.get_size()
		for poly: PackedVector2Array in Geometry2D.intersect_polygons(quad, mask):
			if poly.size() < 3:
				continue
			var uvs: PackedVector2Array = PackedVector2Array()
			for p: Vector2 in poly:
				uvs.append((from.position + (p - spot.position) * ratio) / page_size)
			canvas.draw_colored_polygon(poly, Color.WHITE, uvs, page)
		return
	var shown: Rect2 = spot.intersection(clip)
	if not shown.has_area() or not spot.has_area():
		return
	var ratio: Vector2 = from.size / spot.size
	canvas.draw_texture_rect_region(page, shown, Rect2(from.position + (shown.position - spot.position) * ratio, shown.size * ratio))

static func _layer(canvas: CanvasItem, part: Dictionary, at: Vector2, zoom: float, time: float, clip: Rect2 = Rect2(), mask: PackedVector2Array = PackedVector2Array()) -> void :
	if part.is_empty():
		return
	var frames: Array = part.data.frames
	var frame: Dictionary = frames[frame_at(frames.size(), time)]
	var pivot: Vector2 = Vector2(float(frame.pivot[0]), float(frame.pivot[1]))
	var rect: Rect2 = Rect2(float(frame.rect[0]), float(frame.rect[1]), float(frame.rect[2]), float(frame.rect[3]))
	if rect.size.x <= 0.0 or rect.size.y <= 0.0:
		return
	if clip.has_area() or not mask.is_empty():
		_cut(canvas, part.pages[int(frame.page)], Rect2(at - pivot * zoom, rect.size * zoom), rect, clip, mask)
		return
	canvas.draw_texture_rect_region(part.pages[int(frame.page)], Rect2(at - pivot * zoom, rect.size * zoom), rect)
