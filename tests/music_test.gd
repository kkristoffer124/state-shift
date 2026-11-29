extends Node
## Headless music test:
##   godot --headless --path . res://tests/music_test.tscn -- --bg-test
## Every track loads as a QOA, forward-looping AudioStreamWAV over the whole file; Music
## picks the right track for the menus, cutscenes and each chapter (also with the
## "Chapter music" / "Menu music" settings); real scene changes start / crossfade / keep
## tracks (a restart doesn't restart the music); jingle duck and pause muffle work.

const EXPECTED := ["lab", "lab", "lab", "cryo", "cryo", "sewer", "sewer", "boiler", "boiler", "boiler", "rooftop", "rooftop"]

var _fails := 0


func _ready() -> void:
	_run.call_deferred()


func _check(cond: bool, msg: String) -> void:
	print(("  ok   " if cond else "  FAIL ") + msg)
	if not cond:
		_fails += 1


func _frames(n: int) -> void:
	for i in n:
		await get_tree().process_frame


func _secs(s: float) -> void:
	await get_tree().create_timer(s).timeout


## Track Music picks for a scene with this path (a bare stand-in node, freed again).
func _track_for(path: String) -> String:
	var n := Node.new()
	n.scene_file_path = path
	var t := Music.track_for_scene(n)
	n.free()
	return t


func _goto(path: String) -> void:
	get_tree().change_scene_to_file(path)
	await get_tree().scene_changed
	await _frames(3)


func _put_setting(key: String, value: Variant) -> void:
	# Direct assignment (no save write); Music listens to `changed`.
	Settings.set(key, value)
	Settings.changed.emit(key)


func _run() -> void:
	# Keep this node alive across change_scene_to_file.
	var ph := Node.new()
	get_tree().root.add_child(ph)
	get_tree().current_scene = ph
	Game.testing = true

	# --- Tracks ---------------------------------------------------------------------------
	var total_bytes := 0
	for name in Music.TRACKS:
		var s := Music.stream_for(name) as AudioStreamWAV
		_check(s != null, "%s loads as AudioStreamWAV" % name)
		if s == null:
			continue
		var frames := roundi(s.get_length() * s.mix_rate)
		_check(s.format == AudioStreamWAV.FORMAT_QOA, "%s is QOA compressed" % name)
		_check(s.mix_rate == 22050 and not s.stereo, "%s is 22050 Hz mono" % name)
		_check(s.loop_mode == AudioStreamWAV.LOOP_FORWARD and s.loop_begin == 0 and absi(s.loop_end - frames) <= 1,
			"%s loops forward over the whole file (0..%d of %d)" % [name, s.loop_end, frames])
		_check(s.get_length() >= 40.0 and s.get_length() <= 95.0, "%s is a %.1f s loop" % [name, s.get_length()])
		total_bytes += s.data.size()
	print("  music data: %.2f MB" % (total_bytes / 1048576.0))
	_check(total_bytes < 6 * 1048576, "all music under 6 MB")
	for t in EnvTheme.THEMES:
		_check(Music.AREA_TRACKS.has(t) and Music.TRACKS.has(Music.AREA_TRACKS[t]), "theme %s has a track" % t)

	# --- Track choice -----------------------------------------------------------------------
	_check(_track_for(Game.MENU_SCENE) == "menu", "menu -> menu")
	_check(_track_for(Game.END_SCENE) == "ending", "end screen -> ending")
	_check(_track_for(Game.INTRO_SCENE) == "intro", "intro cutscene -> intro")
	_check(_track_for(Game.ENDING_SCENE) == "ending", "ending cutscene -> ending")
	_check(_track_for("res://tests/music_test.tscn") == Music.KEEP, "unknown scene keeps the music")
	for i in Game.LEVELS.size():
		var t := Music.track_for_chapter(i)
		var theme := Music.level_theme(Game.LEVELS[i])
		_check(t == EXPECTED[i] and t == Music.AREA_TRACKS[theme],
			"chapter %d (%s, %s) -> %s" % [i + 1, Game.LEVELS[i].get_file(), theme, t])
	_put_setting("music_tracks", 2)
	_check(range(Game.LEVELS.size()).all(func(i: int) -> bool: return Music.track_for_chapter(i) == "menu"), "Chapter music: title theme")
	_put_setting("music_tracks", 1)
	var shuffled := range(Game.LEVELS.size()).map(func(i: int) -> String: return Music.track_for_chapter(i))
	var again := range(Game.LEVELS.size()).map(func(i: int) -> String: return Music.track_for_chapter(i))
	_check(shuffled == again and shuffled.all(func(t: String) -> bool: return Music.AREA_TRACKS.values().has(t)),
		"Chapter music: shuffled, stable per chapter %s" % [shuffled])
	_put_setting("music_tracks", 0)
	_put_setting("music_in_menus", false)
	_check(_track_for(Game.MENU_SCENE) == "" and _track_for(Game.INTRO_SCENE) == "intro",
		"Menu music off: menus silent, cutscenes still scored")
	_put_setting("music_in_menus", true)

	# --- Real scene changes -------------------------------------------------------------------
	await _goto(Game.MENU_SCENE)
	var p := Music.active_player()
	_check(Music.current == "menu" and p.playing and p.stream == Music.stream_for("menu"), "menu scene plays the title theme")
	await _goto("res://levels/level_01.tscn")
	_check(Music.current == "lab" and Music.active_player().stream == Music.stream_for("lab"), "chapter 1 plays the lab track")
	var both := Music._players.filter(func(q: AudioStreamPlayer) -> bool: return q.playing).size()
	_check(both == 2, "menu -> lab crossfades (both players running)")
	await _secs(Music.FADE + 0.3)
	_check(not p.playing, "old track stops after the crossfade")
	var starts := Music.starts
	var lab_player := Music.active_player()
	await _goto("res://levels/level_01.tscn") # death / restart reloads the same scene
	_check(Music.starts == starts and Music.active_player() == lab_player and lab_player.playing, "restart keeps the music going")
	await _goto("res://levels/level_04.tscn")
	_check(Music.current == "cryo" and Music.starts == starts + 1, "chapter 4 switches to cryo")
	await _goto("res://levels/level_04.tscn")
	await _goto("res://levels/level_01.tscn")
	_check(Music.current == "lab", "back to lab")

	# Jingle duck.
	Music.duck_for_jingle(0.6)
	await _secs(0.25)
	var ducked_db := Music.active_player().volume_db
	await _secs(1.4)
	_check(ducked_db < Music.active_player().volume_db - 6.0, "music ducks under the jingle (%.1f vs %.1f dB)" % [ducked_db, Music.active_player().volume_db])
	_put_setting("music_jingle_duck", false)
	Music.duck_for_jingle(0.6)
	_check(not Music.is_ducked(), "Duck music for jingles: off")
	_put_setting("music_jingle_duck", true)

	# Pause muffle (needs Game.in_level).
	Game.in_level = true
	get_tree().paused = true
	await _secs(0.6)
	_check(Music.is_muffled() and Music._lowpass.cutoff_hz < 2000.0, "paused: music muffled (%.0f Hz)" % Music._lowpass.cutoff_hz)
	get_tree().paused = false
	await _secs(1.2)
	_check(not Music.is_muffled(), "unpaused: muffle released")
	_put_setting("music_pause_muffle", false)
	get_tree().paused = true
	await _secs(0.4)
	_check(not Music.is_muffled(), "Muffle music when paused: off")
	get_tree().paused = false
	_put_setting("music_pause_muffle", true)
	Game.in_level = false

	# Ending cutscene -> end screen keeps the ending track.
	await _goto(Game.END_SCENE)
	_check(Music.current == "ending", "end screen plays the ending track")
	_put_setting("music_in_menus", false)
	await _frames(2)
	_check(Music.current == "", "turning Menu music off on the end screen fades out")
	_put_setting("music_in_menus", true)
	await _frames(2)
	_check(Music.current == "ending", "and back on")

	Game.testing = false
	print("MUSIC TEST %s (%d failures)" % ["PASSED" if _fails == 0 else "FAILED", _fails])
	get_tree().quit(1 if _fails else 0)
