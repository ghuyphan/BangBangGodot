extends RefCounted

const DATA = preload("map_collision_data.gd")
const CELL: float = 24.0
const HALF_BODY: float = 36.0
const PADDING: float = HALF_BODY - 0.001
const BIN_SIZE: float = 192.0

var available: bool = false
var _bounds: Rect2
var _exterior: Array[Rect2] = []
var _bins: Dictionary = {}


func load_map(map_id: int) -> void:
	var data: Array = DATA.MAPS.get(str(map_id), [])
	available = not data.is_empty()
	_bins.clear()
	_exterior.clear()
	if not available:
		return
	_bounds = _rect(data[0])
	for edges: Array in data[1]:
		_exterior.append(_rect(edges).grow(PADDING))
	for edges: Array in data[2]:
		var wall: Rect2 = _rect(edges).grow(PADDING)
		var first: Vector2i = _bin(wall.position)
		var last: Vector2i = _bin(wall.end)
		for y in range(first.y, last.y + 1):
			for x in range(first.x, last.x + 1):
				_bins.get_or_add(Vector2i(x, y), []).append(wall)


func can_stand(pos: Vector2) -> bool:
	return _in_bounds(pos) and (_grid_clear(pos) or not _terrain_contact(pos, pos))


func can_step(from: Vector2, to: Vector2) -> bool:
	if not can_stand(to) or _contact_any(from, to, _exterior):
		return false
	# The server lets an invalid terrain pose step directly into clear space.
	if not can_stand(from) or not _terrain_contact(from, to):
		return true

	# The floored footprint changes at 36 + 24k on either axis.
	var cuts: Array[float] = [0.0, 1.0]
	_add_cuts(cuts, from.x, to.x)
	_add_cuts(cuts, from.y, to.y)
	cuts.sort()
	var left: float = 0.0
	for right: float in cuts:
		if right == left:
			continue
		if right < 1.0 and not can_stand(from.lerp(to, right)):
			return false
		if not _grid_clear(from.lerp(to, (left + right) * 0.5)) \
				and _terrain_contact(from.lerp(to, left), from.lerp(to, right)):
			return false
		left = right
	return true


func _in_bounds(pos: Vector2) -> bool:
	return pos.x >= _bounds.position.x and pos.y >= _bounds.position.y \
		and pos.x <= _bounds.end.x and pos.y <= _bounds.end.y \
		and not _contact_any(pos, pos, _exterior)


func _grid_clear(pos: Vector2) -> bool:
	var grid: Vector2 = ((pos - Vector2.ONE * HALF_BODY) / CELL).floor() * CELL + Vector2.ONE * HALF_BODY
	return _in_bounds(grid) and not _terrain_contact(grid, grid)


func _terrain_contact(from: Vector2, to: Vector2) -> bool:
	var first: Vector2i = _bin(from.min(to))
	var last: Vector2i = _bin(from.max(to))
	for y in range(first.y, last.y + 1):
		for x in range(first.x, last.x + 1):
			if _contact_any(from, to, _bins.get(Vector2i(x, y), [])):
				return true
	return false


static func _add_cuts(cuts: Array[float], from: float, to: float) -> void:
	if from == to:
		return
	var first: int = floori((minf(from, to) - HALF_BODY) / CELL) + 1
	var last: int = ceili((maxf(from, to) - HALF_BODY) / CELL)
	for cell in range(first, last):
		cuts.append((HALF_BODY + CELL * cell - from) / (to - from))


static func _contact_any(from: Vector2, to: Vector2, walls: Array) -> bool:
	for wall: Rect2 in walls:
		if segment_rect_fraction(from, to, wall) >= 0.0:
			return true
	return false


static func segment_rect_fraction(from: Vector2, to: Vector2, wall: Rect2) -> float:
	var low: float = 0.0
	var high: float = 1.0
	for axis in range(2):
		var start: float = from[axis]
		var delta: float = to[axis] - start
		if is_zero_approx(delta):
			if start < wall.position[axis] or start > wall.end[axis]:
				return -1.0
			continue
		var a: float = (wall.position[axis] - start) / delta
		var b: float = (wall.end[axis] - start) / delta
		low = maxf(low, minf(a, b))
		high = minf(high, maxf(a, b))
		if low > high:
			return -1.0
	return low


static func _bin(pos: Vector2) -> Vector2i:
	return Vector2i((pos / BIN_SIZE).floor())


static func _rect(edges: Array) -> Rect2:
	var origin := Vector2(edges[0], edges[1])
	return Rect2(origin, Vector2(edges[2], edges[3]) - origin)
