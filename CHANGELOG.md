# Changelog

## Unreleased

### Security

An assistant can be talked into a tool call by text it reads in a web page or a file, and a
project may have been made by someone else and copied into CapCut's folder. Neither could be
relied on before; these are closed:

- **`export_captions` and `render_preview` could write over any file, and were marked
  read-only**, which some clients run without asking. Both are now marked as writing a file.
  `export_captions` only writes a path ending in `.srt`, `render_preview` one ending in `.mp4`
  or `.mov`, and a file already there is replaced only with the new `overwrite=true`.
- **A project file could add filters to the preview's FFmpeg filter graph** through a
  background colour, and a filter can read and write files. Colours read from a project must
  now be plain hex.
- **A project file could point its timeline folder outside the project**, so that saving wrote
  a `draft_content.json` into another folder and `duplicate_project` moved that folder. The
  timeline id is now only used as a plain folder name.
- **A project's media path was handed to FFmpeg unchecked** by `preview_timeline`,
  `freeze_frame` and the cover picture, so an address in its place was fetched. Only a file on
  this computer is opened.
- A playback speed in a project file that is not a usable number made `render_preview` run
  until memory ran out.
- `cut_silence` and `analyze_media` could be told where the silences are by text in a media
  file's own tags.
- `transcribe_media` and `auto_captions` took any folder or repository as `model`. Only
  Whisper's own model names are loaded.

### Fixed

- **No silence was found with FFmpeg 9.** It labels its silence lines differently from
  FFmpeg 8, and the stricter reading of those lines (see Security) only knew the old label, so
  `analyze_media`, `cut_silence` and `duck_audio` with `speech_only` saw none.
- **Subtitles whose lines touch were refused.** A caption was placed by its start and its
  length, which rounds to the frame grid twice, so a caption could run one frame into the next
  one that begins exactly where it ends, as the lines of most `.srt` files do. Both ends are
  now put on the grid on their own, and a line that begins up to 0.1 seconds before the
  previous one ends starts where that one ends.
- **An edit could write over work done in CapCut meanwhile.** A long edit (captions from
  speech, a voice-over) read the project, and if the project was opened, changed and closed in
  CapCut before it finished, the older copy was written over it. The save is now refused, and
  nothing is lost.
- **`undo` did not notice restyling done in CapCut.** Only clips coming and going counted as a
  change made there. A new text colour, another frame size or a moved keyframe now count too,
  so that work is kept as a checkpoint before an undo takes it back.
- **A cancelled `batch` could leave the project locked** until the server was restarted.
- **A freeze frame could replace another freeze frame's picture**: two files with the same
  name frozen at the same moment shared one still. The frames shown by `extract_frames` and
  `preview_timeline` could be mixed up the same way.
- **A freeze frame ignored its clip's framing.** A small overlay in a corner became a
  full-size still while held. The still now takes the clip's position, size, rotation,
  opacity, mirroring and crop. Frozen at a clip's very end, it holds the last frame of the
  clip, not the first one after it.
- **`replace_media` dropped the clip's crop.**
- **A time shown by `get_timeline` could not always be given back.** Clips are chained in
  whole microseconds, so three 31-frame clips end at 3.099999s, shown as 3.1; inserting or
  cutting at 3.1 landed one microsecond inside the next clip. A time within a quarter of a
  frame of where a segment begins or ends now means that place.
- **A sped-up clip could come out one frame too long**, and a split near the end of a sped-up
  clip could leave a piece with a place on the timeline and no footage. `check_project`
  reports such a piece in a project that already has one.
- **`duck_audio` with `fade=0` lost the dip**: the music slid down through the speech and
  stayed down.
- **`fade_segment` refused a fade in and a fade out that together fill the clip.**
- **Audio fades could be longer than their clip** after a trim, a split or a speed change.
- **A checkpoint named "auto ..." could be removed** together with the checkpoints `undo`
  makes by itself.
- **A duplicated project kept the original's id in CapCut's mirror files**, which the server
  then stopped keeping up to date.
- **Highlighted words:** highlighting every word was reported as none, and taking the
  highlight away from such a text left it in the highlight's colour.
- **A word spoken across a cut was captioned twice**, once in each clip.
- `cut_silence` counted the pieces of the whole track, and its advice named a parameter that
  does not exist.
- A misspelt key in a clip, caption or keyframe (`source_strat`) was ignored silently, and a
  number that is not a number (`NaN`) was written into the project file. Both are refused.
- `trim_segment` with both `source_end` and `duration`, `delete_segments` with nothing to
  delete and `set_transform` with nothing to change are refused instead of doing something
  else or nothing.
- A check for a running CapCut that fails is taken as "running", not as "not running".
- `copy_segment` copies a mask that is stored in two lists under one id from both.

### Changed

- **Only the main video track ripples by itself.** `trim_segment`, `delete_segments` and
  `set_speed` used to move the later segments on any track unless told not to, so deleting one
  caption pulled every later caption out of step with the speech. Left to themselves they now
  ripple on the main video track only, as CapCut's timeline does. `ripple=true` or `false`
  still decides it either way.
- **A frame size given to `create_project` stays.** A project created as 1080x1920 used to
  take the size of the first clip added, so landscape footage quietly made it landscape.
  Without a size the project still takes the first clip's, as one started in CapCut does.
- An edit that changes nothing saves nothing and uses no undo step. The reply says so.
- Replies to edits carry the note about an unconfirmed CapCut version, `cut_range` returns the
  segments on either side of the cut, `add_transition` the length the transition got, and a
  mirrored clip shows as `flipped`.
- A stored version is written whole or not at all, and a checkpoint saved again under the same
  name replaces the old one only once the new one is stored.

### Added

- `get_transcript`: what is said on a track of the project, in timeline time. It follows every
  clip's trimming, position and speed, so a sentence's times go straight into `cut_range`.
- `shift_segments`: moves everything on a track, or on all tracks, earlier or later by the same
  amount; with a start time it opens or closes a gap there.
- `batch`: a step can use what an earlier step returned (`"$intro.segments[0].id"`), so a clip
  can be added, framed and faded in one undo step. `dry_run=true` runs a batch without saving
  and reports what `check_project` would say about the result.
- `update_text` and `set_transform` take a track instead of a segment: every caption restyled
  or moved in one call.
- `set_transform` with `fit="fill"` sizes a clip to cover the whole frame, `fit="fit"` goes
  back to the whole picture.
- `auto_captions`: `max_words` for word-by-word captions and `uppercase`.
- `split_segment` takes several times at once.
- `set_speed` takes the length a clip should last, as another way to give the speed.
- `add_voiceover`: text to speech with the voices built into Windows, free and offline. It
  speaks text as one clip, or reads the captions on a text track aloud: one clip per sentence,
  each starting with its first caption, spoken faster where it would run into the next one.
  The WAV files are reused when the same line is asked for again.
- `list_voices`: the Windows voices on this computer. PowerShell 7, when installed, also
  offers the newer voices that Windows PowerShell 5.1 does not see.
- `doctor` reports whether text to speech works and which voices there are.

## 0.2.0 (2026-11-18)

### Fixed

- **`undo` could destroy work done in CapCut.** It restored the older version without keeping
  the current one. The state before an undo is now kept: `redo` brings it back, and when the
  project had also been edited in CapCut, a checkpoint is saved and the result says so.
- **A new project could inherit a deleted project's history.** Stored versions were filed by
  project name only. They now carry the timeline's id and are only restored into the project
  they came from.
- **Edits sent in parallel overwrote each other or failed.** Every edit read the project,
  changed it and wrote it back with a shared temporary file name. Edits of one project now take
  turns, inside one server and across server processes.
- **Cutting inside a fade or other keyframe animation dropped keyframes.** A clip split in the
  middle of a fade-in was left invisible. A keyframe with the in-between value is now added at
  the cut.
- **Animations were not re-timed** after a trim, split or speed change, and a split copied the
  entrance and exit to both halves.
- **`render_preview` left a temporary folder behind on every run** and had no time limit.
- **FFmpeg could swallow protocol messages.** Child processes inherited the server's standard
  input, which carries the MCP protocol. It is now closed for every child process.
- **`relink_media` left CapCut's media bin pointing at the old files.** It now repoints the
  media list too, including entries no clip uses, and says when CapCut is running and may put
  its own list back.
- On macOS the check for a running CapCut matched the server's own process.

### Added

- `batch`: several edits in one save and one undo step, all or nothing.
- `redo` and `checkpoint` (named copies that are never dropped). Undo history grew from 30 to
  100 steps and is stored compressed.
- `doctor`: CapCut version, projects folder, FFmpeg and optional parts in one report.
- `check_project`: finds transitions that lead nowhere, text outside the frame, gaps on the
  main track, animations that no longer fit, missing media and more.
- A version guard: projects saved by a CapCut version the server has not been confirmed on
  carry a warning, and versions from 10 on are refused unless `CAPCUT_MCP_ALLOW_UNTESTED=1`.
- `analyze_media`: silences, scene cuts, loudness and a level graph of a media file.
- `cut_silence`: removes the pauses from a talking clip.
- `duck_audio`: lowers music while a voice plays.
- `transcribe_media` and `auto_captions`: speech to text and captions timed to the speech,
  with the optional `transcribe` extra.
- `set_mask`, `set_chroma_key`, `set_audio_effect`.
- Highlighted words in `add_text`, `add_captions` and `update_text`. A change of look no longer
  flattens text that has several styles.
- `get_timeline` can be narrowed to a track type, a track and a stretch of time, or show one
  segment in full.
- `extract_frames` and `preview_timeline` can return one labelled contact sheet.
- English search words for the mostly Chinese catalogue, and several words in one search.
- `render_preview` draws keyframed movement, scale and rotation, blurred and coloured
  backgrounds and text fades, and renders only the part of the timeline that was asked for.
- Projects stored as `draft_info.json` (macOS builds) are read and written in place, and
  CapCut's own mirror copies of the timeline (`template-2.tmp`, which 9.8 also writes under
  `Timelines/<id>/`) are kept identical.
- A third demo builder, `tools/new_features_tour.py`, for checking the new structures in
  CapCut. The demo builders now pass folder overrides on to the server they start; before,
  a test run with `CAPCUT_DRAFTS_DIR` set still wrote into the real CapCut folder.

### Changed

- `undo` returns a short summary of what is left instead of the whole timeline.
- The server is started with `uv run --no-sync python -m capcut_mcp.server`, which works from
  any checkout without a machine-specific path.
- The code is licensed under MIT. A linter configuration and a CI workflow were added.

## 0.1.0 (2026-11-17)

First version: 42 tools for building and editing CapCut desktop projects, a preview renderer,
reuse of library items from the user's projects and a catalogue of items by name.
