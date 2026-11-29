extends Node
## Background music. Autoload "Music".
## Picks a track for every scene the SceneTree changes to (title / end screen, each
## chapter by its environment theme, the two cutscenes) and crossfades to it. Asking for
## the track that is already playing does nothing, so deaths / restarts and chapters of
## the same area keep the music going. Tracks are original loops rendered by
## tools/music/compose.py into assets/music/ (QOA, forward loop over the whole file).
## Plays on the "Music" bus (Settings.music_volume); Settings also has: music_in_menus,
## music_tracks (by area / shuffled / title theme), music_jingle_duck, music_pause_muffle.

const FADE := 1.0
const TRACKS := {
	"menu": "res://assets/music/menu.wav",
	"lab": "res://assets/music/lab.wav",
	"cryo": "res://assets/music/cryo.wav",
	"sewer": "res://assets/music/sewer.wav",
	"boiler": "res://assets/music/boiler.wav",
	"rooftop": "res://assets/music/rooftop.wav",
	"intro": "res://assets/music/intro.wav",
	"ending": "res://assets/music/ending.wav",
}
## Environment theme (EnvTheme.THEMES) -> chapter track.
const AREA_TRACKS := {"lab": "lab", "cryo": "cryo", "sewer": "sewer", "boiler": "boiler", "rooftop": "rooftop"}
## Per-track trim (dB): the cutscene tracks sit under the scenes' own ambience / SFX;
## sewer (-15.9 dB RMS) and cryo (-19.6) are pulled toward the others (~-18.3).
const TRACK_DB := {"intro": -3.0, "ending": -1.5, "sewer": -1.5, "cryo": 1.0}
## track_for_scene() result for scenes Music doesn't know (tests, tools): keep playing.
const KEEP := "-"
const DUCK_DB := -10.0
const MUFFLE_HZ := 650.0
const OPEN_HZ := 20500.0

## Track requested last ("" = silence).
var current := ""
## Counts real (re)starts of a track, so tests can tell a restart from a kept track.
var starts := 0

var _players: Array[AudioStreamPlayer] = []
var _names: Array[String] = ["", ""]
var _mix: Array[float] = [0.0, 0.0]
var _target: Array[float] = [0.0, 0.0]
var _fade_time := FADE
var _active := 0
var _cache := {}
var _shuffled := {} # chapter index -> track (Settings.music_tracks == 1)
var _duck_until := 0.0
var _duck := 0.0 # 0..1
var _bus := -1
var _lowpass: AudioEffectLowPassFilter
var _lowpass_idx := -1
var _cutoff := OPEN_HZ
var _scene_tracks := {}


func _ready() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	for i in 2:
		var p := AudioStreamPlayer.new()
		p.bus = &"Music"
		p.volume_db = -80.0
		add_child(p)
		_players.append(p)
	_scene_tracks = {
		Game.MENU_SCENE: "menu", Game.END_SCENE: "ending",
		Game.INTRO_SCENE: "intro", Game.ENDING_SCENE: "ending",
	}
	_setup_bus()
	get_tree().scene_changed.connect(refresh)
	Settings.changed.connect(_on_setting)
	refresh.call_deferred()


func _exit_tree() -> void:
	# Release the playbacks / streams so quitting mid-track leaks nothing.
	for p in _players:
		p.stop()
		p.stream = null
	_cache.clear()


func _setup_bus() -> void:
	_bus = AudioServer.get_bus_index(&"Music")
	if _bus == -1:
		return
	for i in AudioServer.get_bus_effect_count(_bus):
		if AudioServer.get_bus_effect(_bus, i) is AudioEffectLowPassFilter:
			_lowpass_idx = i
	if _lowpass_idx == -1:
		_lowpass = AudioEffectLowPassFilter.new()
		_lowpass.resonance = 0.4
		AudioServer.add_bus_effect(_bus, _lowpass)
		_lowpass_idx = AudioServer.get_bus_effect_count(_bus) - 1
	else:
		_lowpass = AudioServer.get_bus_effect(_bus, _lowpass_idx)
	_lowpass.cutoff_hz = OPEN_HZ
	AudioServer.set_bus_effect_enabled(_bus, _lowpass_idx, false)


func _on_setting(key: String) -> void:
	if key in ["", "music_in_menus", "music_tracks"]:
		if key in ["", "music_tracks"]:
			_shuffled.clear()
		refresh()


# --- Track choice ------------------------------------------------------------------------

## Re-picks the track for the current scene (called on every scene change).
func refresh() -> void:
	var scene := get_tree().current_scene
	if scene == null:
		return
	var t := track_for_scene(scene)
	if t != KEEP:
		play(t)


## Track for a scene node: menu / cutscenes by path, chapters by their theme.
## Returns KEEP for scenes Music doesn't know.
func track_for_scene(scene: Node) -> String:
	var path := scene.scene_file_path
	if _scene_tracks.has(path):
		var t: String = _scene_tracks[path]
		if path in [Game.MENU_SCENE, Game.END_SCENE] and not Settings.music_in_menus:
			return ""
		return t
	var theme = scene.get("theme")
	var idx := Game.LEVELS.find(path)
	if idx != -1:
		return track_for_chapter(idx, theme if theme is String else "")
	if theme is String and AREA_TRACKS.has(theme):
		return _chapter_track(-1, theme)
	return KEEP


## Track for chapter `index` (0-based). `theme` = its environment theme if already known
## (else read from the level file without instancing it).
func track_for_chapter(index: int, theme := "") -> String:
	if theme == "" and index >= 0 and index < Game.LEVELS.size():
		theme = level_theme(Game.LEVELS[index])
	return _chapter_track(index, theme)


func _chapter_track(index: int, theme: String) -> String:
	match Settings.music_tracks:
		2:
			return "menu"
		1:
			if not _shuffled.has(index):
				var pool: Array = AREA_TRACKS.values()
				if pool.size() > 1:
					pool.erase(current)
				_shuffled[index] = pool[randi() % pool.size()]
			return _shuffled[index]
	return AREA_TRACKS.get(theme, AREA_TRACKS[EnvTheme.DEFAULT])


## A level's `theme` (root node property) read from its PackedScene state.
static func level_theme(path: String) -> String:
	var ps := load(path) as PackedScene
	if ps:
		var st := ps.get_state()
		for i in st.get_node_property_count(0):
			if st.get_node_property_name(0, i) == &"theme":
				var v = st.get_node_property_value(0, i)
				if v is String:
					return v
	return EnvTheme.DEFAULT


# --- Playback ----------------------------------------------------------------------------

func stream_for(track: String) -> AudioStream:
	if not TRACKS.has(track):
		return null
	if not _cache.has(track):
		_cache[track] = load(TRACKS[track])
	return _cache[track]


## Crossfades to `track` ("" fades to silence). The same track keeps playing.
func play(track: String, fade := FADE) -> void:
	if track == current:
		return
	current = track
	_fade_time = maxf(fade, 0.01)
	var other := 1 - _active
	if track == "":
		_target[_active] = 0.0
		_target[other] = 0.0
		return
	# Coming back to the track that is still fading out: fade it back in.
	if _names[other] == track and _players[other].playing:
		_target[_active] = 0.0
		_active = other
		_target[_active] = 1.0
		return
	if _names[_active] == track and _players[_active].playing:
		_target[_active] = 1.0
		_target[other] = 0.0
		return
	var stream := stream_for(track)
	if stream == null:
		push_warning("Music: unknown track %s" % track)
		return
	_target[_active] = 0.0
	_active = other
	var p := _players[_active]
	p.stream = stream
	_names[_active] = track
	_mix[_active] = 0.0
	_target[_active] = 1.0
	p.volume_db = -80.0
	p.play()
	starts += 1


func stop(fade := FADE) -> void:
	play("", fade)


## Ducks the music under a jingle for `seconds` (Settings.music_jingle_duck).
func duck_for_jingle(seconds := 1.6) -> void:
	if Settings.music_jingle_duck:
		_duck_until = Time.get_ticks_msec() / 1000.0 + seconds


func is_ducked() -> bool:
	return Time.get_ticks_msec() / 1000.0 < _duck_until


func is_muffled() -> bool:
	return _cutoff < OPEN_HZ * 0.99


## The player currently fading in / playing the current track.
func active_player() -> AudioStreamPlayer:
	return _players[_active]


func _process(delta: float) -> void:
	# Scene loads can make one frame very long: don't let that skip the crossfade.
	delta = minf(delta, 0.05)
	# Crossfade (equal power) + jingle duck.
	var want_duck := 1.0 if is_ducked() else 0.0
	_duck = move_toward(_duck, want_duck, delta / (0.08 if want_duck > _duck else 0.6))
	# No point decoding a silent track: pause while the music volume is at zero.
	var silent := Settings.music_volume <= 0.001
	for i in 2:
		var p := _players[i]
		_mix[i] = move_toward(_mix[i], _target[i], delta / _fade_time)
		if not p.playing:
			continue
		if _mix[i] <= 0.0 and _target[i] <= 0.0:
			p.stop()
			_names[i] = ""
			continue
		var g := sin(_mix[i] * PI * 0.5)
		var db := linear_to_db(maxf(g, 0.0001)) + float(TRACK_DB.get(_names[i], 0.0)) + DUCK_DB * _duck
		# Only touch the player when something changed: on the web build music plays as
		# Web Audio samples, and every stream_paused write re-pauses/resumes the sample
		# (restarting its buffer source), which made the music stutter every frame.
		if absf(p.volume_db - db) > 0.05:
			p.volume_db = db
		if p.stream_paused != silent:
			p.stream_paused = silent
	# Pause muffle: low-pass the music bus while the pause menu is open in a chapter.
	if _lowpass:
		var muffle := Settings.music_pause_muffle and Game.in_level and get_tree().paused
		var want := MUFFLE_HZ if muffle else OPEN_HZ
		_cutoff = want if absf(log(_cutoff / want)) < 0.01 else exp(lerpf(log(_cutoff), log(want), minf(1.0, delta * 8.0)))
		_lowpass.cutoff_hz = _cutoff
		var on := is_muffled()
		if AudioServer.is_bus_effect_enabled(_bus, _lowpass_idx) != on:
			AudioServer.set_bus_effect_enabled(_bus, _lowpass_idx, on)
