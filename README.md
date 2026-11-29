# State Shift

Entry for **GitHub Game Off 2026** (theme: **SHIFT**) — https://itch.io/jam/game-off-2026

You are Sample 47, a blob of H2O escaping a lab. Shift between **ICE**, **WATER** and **STEAM** to get through 12 chapters, and every chapter shifts the camera too: side-scroller, top-down, third person, isometric, 2.5D side view and first person.

| State | Feel | Can | Can't |
|---|---|---|---|
| ICE | heavy, slippery | survive spikes, slide, shatter cracked floors by falling | pass grates, jump |
| WATER | small, nimble | jump, drip through grates and drains | touch spikes |
| STEAM | floats up, drifts | rise, pass grates and vents, ride fans | touch spikes, go down |

## Controls
- Move: **A/D** (side views) or **WASD** (top-down and 3D) · Jump: **Space**
- Heat up: **E** / **Shift** · Cool down: **Q** / **Ctrl**
- 3D chapters: mouse to look · **Z/X** turn the view · **C** recentre
- **R** restart chapter · **Esc** pause (settings, chapter select)

## Chapters
| # | Chapter | Perspective | Scene |
|---|---|---|---|
| 1 | Drip | Side-scroller | `levels/level_01.tscn` |
| 2 | Freeze | Top-down | `levels/level_02_topdown.tscn` |
| 3 | Rise | Third person | `levels/level_03_3d.tscn` |
| 4 | Shatter | Side-scroller | `levels/level_04.tscn` |
| 5 | Pressure | Isometric | `levels/level_05_3d.tscn` |
| 6 | Crosswind | 2.5D side view | `levels/level_06_3d.tscn` |
| 7 | Sieve | Top-down | `levels/level_07_topdown.tscn` |
| 8 | Chain Reaction | First person | `levels/level_08_3d.tscn` |
| 9 | Thermals | Side-scroller | `levels/level_09.tscn` |
| 10 | Momentum | Isometric | `levels/level_10_3d.tscn` |
| 11 | Flue | Side-scroller | `levels/level_11.tscn` |
| 12 | Meltdown | Third person | `levels/level_12_3d.tscn` |

## Project layout
- `scripts/` — 2D player and fluid sim (`player.gd`, `fluid_body.gd`, `fluid_world.gd`), autoloads (`game.gd`, `save.gd`, `settings.gd`, `sfx.gd`, `music.gd`), UI in `scripts/ui/`.
- `scripts/topdown/` — top-down mode (`TdLevel`, `TdTerrain`, `TdPlayer`).
- `scripts/v3d/` — 3D modes (`Level3D`, `Player3D`, `CameraRig3D` with third-person / first-person / 2.5D / isometric cameras).
- `tools/levelgen/` — Python generators for the top-down and 3D levels (edit the generator, then regenerate).
- `tools/music/compose.py` — synthesizes the soundtrack into `assets/music/`.
- `tools/icon/make_icon.py` — builds `icon.png` from the logo art.

Engine: Godot 4.7, GL Compatibility renderer, web export without threads.

## Testing
```
godot --headless --path . res://tests/smoke_test.tscn
godot --headless --path . res://tests/menu_test.tscn
godot --headless --path . res://tests/settings_test.tscn
godot --headless --path . res://tests/cutscene_test.tscn
godot --headless --path . res://tests/music_test.tscn
godot --headless --fixed-fps 120 --path . res://tests/topdown_test.tscn
godot --headless --fixed-fps 120 --path . res://tests/v3d_test.tscn
godot --headless --fixed-fps 120 --path . res://tests/levels_test.tscn
```
Web export preset "Web" writes to `../state-shift-builds/web/` (zip that folder for itch.io). `tests/promo_shots.tscn` saves one screenshot per chapter.

## AI disclosure
Made with heavy AI assistance: code, level design and tools were written with Claude Code (Anthropic); art and animation were made with Claude Design from the author's briefs; music and sound effects are synthesized by code written with Claude. Game design, direction and playtesting are by the author.

## Credits
- Font: [Pixelify Sans](https://github.com/google/fonts/tree/main/ofl/pixelifysans) — SIL Open Font License (`assets/fonts/OFL.txt`).
