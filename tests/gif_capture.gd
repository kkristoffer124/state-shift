extends Node
## Windowed (off-screen) run that plays one chapter's scripted solution (reused from
## levels_test / topdown_test / v3d_test) at real speed and saves every Nth rendered
## frame as a PNG, for itch.io GIFs:
##   godot --position -20000,-20000 --resolution 960x540 --fixed-fps 60 --path . \
##     res://tests/gif_capture.tscn -- --bg-test --chapter=4 --out=<dir> [--every=4] [--no-hud]


## The solvers from the headless tests, with their own test runners switched off.
class Side extends "res://tests/levels_test.gd":
	func _ready() -> void:
		pass


class Top extends "res://tests/topdown_test.gd":
	func _ready() -> void:
		pass


class V3 extends "res://tests/v3d_test.gd":
	func _ready() -> void:
		pass


var out := "user://gif_capture"
var every := 4
var chapter := 1
var hud := true
var _rec := false
var _n := 0
var _saved := 0


func _ready() -> void:
	Game.testing = true
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--out="):
			out = a.substr(6)
		elif a.begins_with("--chapter="):
			chapter = int(a.substr(10))
		elif a.begins_with("--every="):
			every = int(a.substr(8))
		elif a == "--no-hud":
			hud = false
	DirAccess.make_dir_recursive_absolute(out)
	# The project starts maximized: force a 960x540 off-screen window so frames are 16:9.
	var win := get_window()
	win.mode = Window.MODE_WINDOWED
	win.size = Vector2i(960, 540)
	win.position = Vector2i(-20000, -20000)
	for i in 3:
		await get_tree().process_frame
	var idx := chapter - 1
	var level: Node = load(Game.LEVELS[idx]).instantiate()
	add_child(level)
	var player: Node = level.get_node("Player")
	# Game.on_level_ready skips the HUD while testing: wire it up by hand.
	Hud.visible = hud
	if hud:
		player.state_changed.connect(func(s: int) -> void: Game.state_changed.emit(s))
		Game.state_changed.emit(player.state)
		Game.level_changed.emit(level.level_name, idx, Game.LEVELS.size())
		Game.deaths_changed.emit(0)
	var solver: Node
	var path: String = Game.LEVELS[idx]
	if path.ends_with("_3d.tscn"):
		solver = V3.new()
		solver.level = level
	elif path.ends_with("_topdown.tscn"):
		solver = Top.new()
		solver.level = level
	else:
		solver = Side.new()
	solver.p = player
	add_child(solver)
	_rec = true
	await solver._wait(20 if solver is Top else 30)
	await solver.call("_solve_%02d" % chapter)
	await solver._until(func() -> bool: return player.won or player.dead, 300)
	solver._release_all()
	print("GIF CAPTURE ch%d won=%s dead=%s frames=%d" % [chapter, player.won, player.dead, _saved])
	# A second of the win afterwards.
	for i in 60:
		await get_tree().process_frame
	_rec = false
	get_tree().quit()


func _process(_delta: float) -> void:
	if not _rec:
		return
	if _n % every == 0:
		var img := get_viewport().get_texture().get_image()
		img.save_png(out.path_join("f%04d.png" % _saved))
		_saved += 1
	_n += 1
