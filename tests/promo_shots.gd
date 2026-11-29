extends Node
## Windowed run that saves one in-game screenshot per chapter (itch page / promo):
##   godot --position -20000,-20000 --path . res://tests/promo_shots.tscn -- --bg-test --out=<dir>

func _ready() -> void:
	Game.testing = true
	var out := "user://promo_shots"
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--out="):
			out = a.substr(6)
	DirAccess.make_dir_recursive_absolute(out)
	for i in Game.LEVELS.size():
		var level: Node = load(Game.LEVELS[i]).instantiate()
		add_child(level)
		Hud.visible = false
		for f in 150:
			await get_tree().process_frame
		var img := get_viewport().get_texture().get_image()
		img.save_png(out.path_join("ch%02d.png" % (i + 1)))
		level.queue_free()
		await get_tree().process_frame
	get_tree().quit()
