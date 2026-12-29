"""Edits that used to go subtly wrong, and the tools that save an assistant many calls:
which tracks ripple, times on a frame edge, captions that touch, whole-track changes, batches
whose steps use each other's results, and saves that must not lose work."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time

import pytest
from mcp import Client

from capcut_mcp import analysis, assist, draft, lint, schema
from capcut_mcp.draft import Project
from capcut_mcp.env import CapCutError, data_dir
from capcut_mcp.server import mcp
from test_project import check_integrity, reopen, segments


def run(scenario):
    async def wrapper():
        async with Client(mcp) as client:
            return await scenario(client)
    return asyncio.run(wrapper())


def payload(result):
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


def spans(project: Project, kind: str, track: int = 0) -> list[tuple[float, float]]:
    return [(round(project._start(s) / 1e6, 3), round(project._end(s) / 1e6, 3))
            for s in segments(project, kind, track)]


def text_on(project: Project, seg: dict) -> str:
    return schema.text_of(project.find_material(seg["material_id"])[1])


def colours(project: Project, seg: dict) -> list[str]:
    content = json.loads(project.find_material(seg["material_id"])[1]["content"])
    return [schema._fill_hex(style) for style in content["styles"]]


# --------------------------------------------------------------- which tracks ripple

def test_only_the_main_track_closes_up_by_itself(drafts, media):
    project = Project.create("Demo", 1920, 1080, 30)
    first = project.add_clip(media["image"], duration=2)
    project.add_clip(media["image"], duration=2)
    captions = [project.add_text(word, start=at, duration=1) for word, at in (("one", 0), ("two", 2), ("three", 4))]
    sounds = [project.add_audio(media["audio"], start=at, duration=1) for at in (0, 3)]

    project.delete([captions[0]["id"]])
    project.trim(captions[1]["id"], duration=0.5)
    project.delete([sounds[0]["id"]])
    assert spans(project, "text") == [(2.0, 2.5), (4.0, 5.0)]  # the later captions kept their times
    assert spans(project, "audio") == [(3.0, 4.0)]

    project.delete([first["id"]])
    assert spans(project, "video") == [(0.0, 2.0)]  # the main track is magnetic, as in CapCut


def test_ripple_can_still_be_asked_for_on_any_track(drafts, media):
    project = Project.create("Demo", 1920, 1080, 30)
    captions = [project.add_text(word, start=at, duration=1) for word, at in (("one", 0), ("two", 2))]
    project.delete([captions[0]["id"]], ripple=True)
    assert spans(project, "text") == [(1.0, 2.0)]


def test_a_caption_made_longer_without_ripple_must_fit(drafts):
    project = Project.create("Demo", 1920, 1080, 30)
    first = project.add_text("one", start=0, duration=1)
    project.add_text("two", start=1.5, duration=1)
    with pytest.raises(CapCutError, match="overlap"):
        project.trim(first["id"], duration=2)


# ----------------------------------------------------------------- times on an edge

def test_a_time_get_timeline_shows_can_be_given_back(drafts, tmp_path):
    """Clips of 31 frames end at 1.033333s, 2.066666s and 3.099999s. The timeline shows the last
    as 3.1, and 3.1 asked for again used to land one microsecond inside the next clip."""
    clip = tmp_path / "frames31.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=30",
                    "-frames:v", "31", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)], check=True)
    project = Project.create("Demo", 1920, 1080, 30)
    for _ in range(4):
        project.add_clip(str(clip), start_us=project._track_end(project.track("video", 0, create=True)))
    third, fourth = segments(project)[2:]
    assert project._end(third) == 3_099_999 and project.describe()["tracks"][0]["segments"][2]["end"] == 3.1

    still = tmp_path / "still.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:size=160x120",
                    "-frames:v", "1", str(still)], check=True)
    inserted = project.add_clip(str(still), start=3.1, duration=1, ripple=True)
    assert project._start(inserted) == 3_099_999
    assert project._start(fourth) == project._end(inserted)

    removed = project.cut_range(2.067, 3.1)  # exactly the third clip, by the times shown
    assert removed == [third["id"][:8]]
    assert len(segments(project)) == 4  # nothing was split into a sliver
    check_integrity(reopen(project))


def test_a_sped_up_clip_of_whole_frames_keeps_its_frame_count(drafts, media):
    project = Project.create("Demo", 1920, 1080, 30)
    # 0.033333s to 3.9s is 116 frames, but 3,866,667 whole microseconds: a hair over. At double
    # speed that is 58 frames, and the hair used to round it up to 59.
    seg = project.add_clip(media["video"], source_start=1 / 30, source_end=3.9, speed=2)
    assert seg["source_timerange"]["duration"] == 3_866_667
    assert round(seg["target_timerange"]["duration"] * 30 / 1e6) == 58


def test_a_split_never_leaves_a_piece_without_footage(drafts, media):
    project = Project.create("Demo", 1920, 1080, 30)
    seg = project.add_clip(media["video"], source_start=0.1, source_end=3.0, speed=3)
    last_frame = project._end(seg) - round(1e6 / 30)
    left, right = project._split_at(project.track("video", 0), seg, last_frame)
    assert left["source_timerange"]["duration"] > 0 and right["source_timerange"]["duration"] > 0
    assert right["source_timerange"]["start"] == left["source_timerange"]["start"] + left["source_timerange"]["duration"]
    assert "no footage" not in json.dumps(lint.check(project))

    right["source_timerange"]["duration"] = 0  # a project damaged this way is reported
    assert any("no footage" in line for line in lint.check(project)["problems"])


def test_split_at_several_times(drafts, media):
    project = Project.create("Demo", 1920, 1080, 30)
    seg = project.add_clip(media["video"])
    pieces = project.split_many(seg["id"], [3, 1, 2, 1])
    assert spans(project, "video") == [(0, 1), (1, 2), (2, 3), (3, 4)]
    assert [p["id"] for p in pieces] == [s["id"] for s in segments(project)]
    assert [round(p["source_timerange"]["start"] / 1e6) for p in pieces] == [0, 1, 2, 3]
    with pytest.raises(CapCutError, match="not inside"):
        project.split_many(pieces[0]["id"], [0.5, 2.5])
    check_integrity(reopen(project))


def test_speed_from_the_length_a_clip_should_last(drafts, media):
    project = Project.create("Demo", 1920, 1080, 30)
    seg = project.add_clip(media["video"])
    project.add_clip(media["image"], duration=1)
    project.set_speed(seg["id"], duration=2)
    assert seg["speed"] == pytest.approx(2.0) and spans(project, "video") == [(0, 2), (2, 3)]
    with pytest.raises(CapCutError, match="between 0.1 and 100"):
        project.set_speed(seg["id"], duration=60)
    with pytest.raises(CapCutError, match="not both"):
        project.set_speed(seg["id"], speed=2, duration=2)


def test_moving_a_whole_track_keeps_its_spacing(drafts, media):
    project = Project.create("Demo", 1920, 1080, 30)
    project.add_clip(media["video"])
    for word, at in (("one", 1), ("two", 2.5), ("three", 3.5)):
        project.add_text(word, start=at, duration=0.5)
    assert project.shift(-0.5, kind="text") == {"segments_moved": 3, "moved_by": -0.5}
    assert spans(project, "text") == [(0.5, 1.0), (2.0, 2.5), (3.0, 3.5)]
    with pytest.raises(CapCutError, match="0.5s at most"):
        project.shift(-1, kind="text")

    project.shift(1, kind="text", start=2)  # only what begins at 2s or later
    assert spans(project, "text") == [(0.5, 1.0), (3.0, 3.5), (4.0, 4.5)]
    with pytest.raises(CapCutError, match="room for 2.0s"):
        project.shift(-2.5, kind="text", start=3)

    project.shift(2, start=2, all_tracks=True)  # nothing on the video track begins at 2s or later
    assert spans(project, "video") == [(0, 4)] and spans(project, "text")[1] == (5.0, 5.5)
    check_integrity(reopen(project))


# --------------------------------------------------------------------------- captions

def test_captions_that_touch_do_not_collide(drafts):
    """A caption placed by its start and its length is rounded twice. Cue 2 here used to run
    one frame into cue 3 and the whole subtitle file was refused."""
    project = Project.create("Demo", 1080, 1920, 30)
    cues = [(0.02, 0.353, "a"), (0.353, 1.34, "b"), (1.34, 2.01, "c"), (2.01, 3.385, "d"), (3.385, 4.0, "e")]
    added = project.add_captions(cues)
    assert len(added) == 5
    placed = spans(project, "text")
    assert all(first[1] == second[0] for first, second in zip(placed, placed[1:]))
    frames = [project._start(s) * 30 / 1e6 for s in added]
    assert all(abs(at - round(at)) < 1e-3 for at in frames)  # every caption begins on a frame
    check_integrity(reopen(project))


def test_a_small_overlap_in_a_subtitle_file_is_closed_and_a_real_one_refused(drafts):
    project = Project.create("Demo", 1080, 1920, 30)
    project.add_captions([(0, 1.05, "first"), (1.0, 2.0, "second")])
    assert spans(project, "text") == [(0.0, 1.067), (1.067, 2.0)]
    with pytest.raises(CapCutError, match="'fourth' .3.0s. starts before 'third' has ended"):
        project.add_captions([(2.5, 4.0, "third"), (3.0, 5.0, "fourth")], track=0)


def test_every_caption_on_a_track_is_restyled_and_moved_in_one_call(drafts, media):
    async def scenario(client):
        payload(await client.call_tool("create_project", {"name": "Subs", "width": 1080, "height": 1920}))
        payload(await client.call_tool("add_text", {"project": "Subs", "text": "Title", "start": 0, "duration": 1}))
        payload(await client.call_tool("add_captions", {"project": "Subs", "track": 1, "captions": [
            {"text": "one fine day", "start": 0, "end": 1}, {"text": "another day", "start": 1, "end": 2}]}))
        restyled = payload(await client.call_tool("update_text", {
            "project": "Subs", "track": 1, "size": 12, "color": "#00FF00", "highlight": ["day"]}))
        moved = payload(await client.call_tool("set_transform", {
            "project": "Subs", "type": "text", "track": 1, "y": -0.5}))
        both = await client.call_tool("update_text", {"project": "Subs", "track": 1, "text": "same"})
        neither = await client.call_tool("set_transform", {"project": "Subs", "y": 0.1})
        return restyled, moved, both, neither

    restyled, moved, both, neither = run(scenario)
    assert restyled["texts_changed"] == 2 and restyled["texts_with_highlights"] == 2
    assert moved["segments_changed"] == 2
    assert both.is_error and "one segment" in both.content[0].text
    assert neither.is_error and "segment" in neither.content[0].text

    project = Project.open("Subs")
    title, = segments(project, "text", 0)
    assert schema.text_style_of(project.find_material(title["material_id"])[1])["size"] == 15.0
    assert title["clip"]["transform"]["y"] == 0.0
    for seg in segments(project, "text", 1):
        style = schema.text_style_of(project.find_material(seg["material_id"])[1])
        assert style["size"] == 12.0 and style["color"] == "#00FF00"
        assert style["other_styles"] == [{"text": "day", "color": "#FFD400"}]
        assert seg["clip"]["transform"]["y"] == -0.5


def test_highlighting_every_word_is_counted_and_can_be_taken_away(drafts):
    async def scenario(client):
        payload(await client.call_tool("create_project", {"name": "Hi"}))
        added = payload(await client.call_tool("add_text", {
            "project": "Hi", "text": "SALE", "start": 0, "duration": 1, "color": "#FFFFFF", "highlight": ["sale"]}))
        mostly = payload(await client.call_tool("add_text", {
            "project": "Hi", "text": "big big sale", "start": 1, "duration": 1, "highlight": ["big big"]}))
        return added, mostly

    added, mostly = run(scenario)
    assert added["highlighted"] == 1 and mostly["highlighted"] == 1
    project = Project.open("Hi")
    whole, part = segments(project, "text")
    assert colours(project, whole) == ["#FFD400"]
    # The highlight covers most of the second text; its own colour is still the white one.
    assert schema.text_style_of(project.find_material(part["material_id"])[1])["color"] == "#FFFFFF"

    project.update_text(whole["id"], highlight=[])
    project.update_text(part["id"], highlight=[])
    assert colours(project, whole) == ["#FFFFFF"] and colours(project, part) == ["#FFFFFF"]


WORDS = [("So", 0.1, 0.3), ("this", 0.35, 0.6), ("is", 0.65, 0.8), ("great.", 0.85, 1.3),
         ("Um,", 2.0, 2.3), ("next", 2.4, 2.8), ("point.", 2.9, 3.4)]


@pytest.fixture
def heard(monkeypatch):
    monkeypatch.setattr(analysis, "_run_whisper", lambda file, model, language: {
        "language": "en", "words": [{"word": w, "start": a, "end": b} for w, a, b in WORDS],
        "segments": [{"start": 0.1, "end": 3.4, "text": " ".join(w for w, _, _ in WORDS)}]})


def test_word_by_word_captions(drafts, media, heard):
    project = Project.create("Talk", 1080, 1920, 30)
    project.add_clip(media["video"])
    result = assist.auto_captions(project, max_words=2, uppercase=True, size=12.0)
    lines = [text_on(project, s) for s in segments(project, "text")]
    assert lines == ["SO THIS", "IS GREAT.", "UM, NEXT", "POINT."] and result["captions_added"] == 4
    assert analysis.group_words([{"word": w, "start": a, "end": b} for w, a, b in WORDS], max_words=1)[4]["text"] == "Um,"
    with pytest.raises(CapCutError, match="at least 1"):
        analysis.group_words([], max_words=0)


def test_the_transcript_is_in_timeline_time(drafts, media, heard):
    project = Project.create("Talk", 1080, 1920, 30)
    project.add_clip(media["image"], duration=2)                  # nothing said here
    talk = project.add_clip(media["video"], source_start=1.5)     # its file's 2.0s is the timeline's 2.5s
    found = assist.transcript(project, words=True)
    assert found["lines"] == [{"start": 2.5, "end": 3.9, "segment": talk["id"][:8], "text": "Um, next point."}]
    assert [w["word"] for w in found["words"]] == ["Um,", "next", "point."]
    assert assist.transcript(project, start=10)["lines"] == []

    # The times can be handed straight to an edit: cutting the line removes exactly that speech.
    project.cut_range(found["lines"][0]["start"], found["lines"][0]["end"], all_tracks=True)
    assert assist.transcript(project)["lines"] == []


def test_a_word_across_a_cut_is_heard_once(drafts, media, monkeypatch):
    monkeypatch.setattr(analysis, "_run_whisper", lambda file, model, language: {
        "language": "en", "words": [{"word": "split", "start": 0.9, "end": 1.1}], "segments": []})
    before = analysis.transcribe(media["video"], end=1.0)["words"]
    after = analysis.transcribe(media["video"], start=1.0)["words"]
    assert len(before) + len(after) == 1


# ----------------------------------------------------------------------- the picture

def test_fill_covers_the_frame_and_fit_goes_back(drafts, media):
    project = Project.create("Vertical", 1080, 1920, 30)
    wide = project.add_clip(media["silent"])  # 640x360 in a 1080x1920 frame
    project.set_canvas(1080, 1920)
    project.set_transform(wide["id"], fit="fill", x=0.3)
    # Fitted, it is 1080 wide and 607.5 high; covering 1920 of height takes 1920 / 607.5.
    assert wide["clip"]["scale"]["x"] == pytest.approx(1920 / 607.5, rel=1e-4)
    assert wide["clip"]["transform"]["x"] == 0.3  # placed by the caller, so not centred

    project.set_transform(wide["id"], fit="fit")
    assert wide["clip"]["scale"] == {"x": 1.0, "y": 1.0} and wide["clip"]["transform"]["x"] == 0.0

    project.crop(wide["id"], left=0.25, right=0.25)  # now 320x360
    project.set_transform(wide["id"], fit="fill")
    assert wide["clip"]["scale"]["x"] == pytest.approx(1920 / (360 * 1080 / 320), rel=1e-4)

    project.add_clip(media["silent"])
    changed = project.set_track_transform("video", 0, fit="fill")
    assert len(changed) == 2 and all(s["clip"]["scale"]["x"] > 1 for s in changed)
    title = project.add_text("Hi", start=0, duration=1)
    with pytest.raises(CapCutError, match="video and image"):
        project.set_transform(title["id"], fit="fill")


def test_a_frame_size_that_was_asked_for_stays(drafts, media):
    async def scenario(client):
        fixed = payload(await client.call_tool("create_project", {"name": "Vertical", "width": 1080, "height": 1920}))
        loose = payload(await client.call_tool("create_project", {"name": "Loose"}))
        half = await client.call_tool("create_project", {"name": "Half", "width": 1080})
        sizes = []
        for name in ("Vertical", "Loose"):
            payload(await client.call_tool("add_clips", {"project": name, "clips": [{"path": media["silent"]}]}))
            sizes.append(payload(await client.call_tool("get_timeline", {"project": name}))["canvas"])
        return fixed, loose, half, sizes

    fixed, loose, half, sizes = run(scenario)
    assert fixed["canvas"] == "1080x1920" and "first clip" in loose["canvas"]
    assert half.is_error and "both" in half.content[0].text
    assert sizes == ["1080x1920", "640x360"]


def test_replacing_a_clips_file_keeps_its_crop(drafts, media):
    project = Project.create("Demo", 1920, 1080, 30)
    seg = project.add_clip(media["video"], source_end=2)
    project.crop(seg["id"], left=0.25)
    project.replace_media(seg["id"], media["silent"])
    project = reopen(project)
    assert project.describe()["tracks"][0]["segments"][0]["crop"] == {"left": 0.25, "top": 0.0, "right": 0.0, "bottom": 0.0}
    assert project.describe()["tracks"][0]["segments"][0]["file"].endswith("silent.mp4")


def test_a_freeze_frame_keeps_the_framing_and_its_own_file(drafts, media, tmp_path):
    project = Project.create("Demo", 1920, 1080, 30)
    project.add_clip(media["video"])
    overlay = project.add_clip(media["silent"], track=1, start=0)
    project.set_transform(overlay["id"], x=0.6, y=0.6, scale=0.3, rotation=10, opacity=0.8, flip_horizontal=True)
    project.crop(overlay["id"], top=0.1)
    held = project.freeze_frame(overlay["id"], at=3.0, duration=1)  # at the clip's very end
    assert held["clip"]["transform"] == {"x": 0.6, "y": 0.6} and held["clip"]["scale"]["x"] == 0.3
    assert held["clip"]["rotation"] == 10 and held["clip"]["alpha"] == 0.8 and held["clip"]["flip"]["horizontal"]
    described = project._describe_segment(project.track("video", 1), held)
    assert described["crop"]["top"] == 0.1 and described["flipped"] == ["horizontal"]
    check_integrity(reopen(project))

    # A second file with the same name, frozen at the same moment, gets a still of its own.
    other = tmp_path / "silent.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=green:size=640x360:rate=30",
                    "-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(other)], check=True)
    first = project.add_clip(media["silent"], track=2, start=0)
    second = project.add_clip(str(other), track=3, start=0)
    stills = [project._main_material(project.track("video", n), project.freeze_frame(seg["id"], at=1.0))["path"]
              for n, seg in ((2, first), (3, second))]
    assert stills[0] != stills[1]


def test_fades_that_meet_and_fades_longer_than_the_clip(drafts, media):
    project = Project.create("Demo", 1920, 1080, 30)
    card = project.add_clip(media["image"], duration=2)
    project.fade(card["id"], 1, 1)  # used to be refused: two keyframes on the same frame
    points = [(f["time_offset"], f["values"][0]) for f in card["common_keyframes"][0]["keyframe_list"]]
    assert points == [(0, 0.0), (1_000_000, 1.0), (2_000_000, 0.0)]

    music = project.add_audio(media["audio"], fade_in=2, fade_out=2)
    project.set_speed(music["id"], 4)  # 1.5s long now
    fade = project._helper(music, "audio_fades")
    assert fade["fade_in_duration"] + fade["fade_out_duration"] == music["target_timerange"]["duration"]

    voice = project.add_audio(media["audio"], track=1, fade_in=2)
    left, _ = project.split(voice["id"], 1)
    assert project._helper(left, "audio_fades")["fade_in_duration"] == 1_000_000


def test_ducking_at_once_still_goes_down_and_comes_back(drafts, media):
    project = Project.create("Mix", 1920, 1080, 30)
    music = project.add_audio(media["audio"])
    project.add_audio(media["audio"], track=1, start=2, duration=2)
    assist.duck(project, music["id"], under_track=1, fade=0)
    values = [round(f["values"][0], 2) for f in music["common_keyframes"][0]["keyframe_list"]]
    assert values == [1.0, 0.25, 0.25, 1.0]


def test_cutting_silence_reports_this_clips_pieces(drafts, media, monkeypatch):
    monkeypatch.setattr(analysis, "detect_silence", lambda *a, **k: {
        "silences": [{"start": 1.0, "end": 2.0}], "sounds": [], "silent_seconds": 1.0, "analysed": {}})
    project = Project.create("Talk", 1920, 1080, 30)
    project.add_clip(media["image"], duration=1)
    talk = project.add_clip(media["video"])
    project.add_clip(media["image"], duration=1)
    result = assist.cut_silence(project, talk["id"], keep=0)
    assert result["pieces_left"] == 2 and len(segments(project)) == 4
    assert result["pieces"] == [s["id"][:8] for s in segments(project)[1:3]]


# ------------------------------------------------------------------------------ batch

def test_a_batch_step_uses_what_an_earlier_step_returned(drafts, media):
    async def scenario(client):
        payload(await client.call_tool("create_project", {"name": "Refs"}))
        done = payload(await client.call_tool("batch", {"project": "Refs", "edits": [
            {"id": "clip", "tool": "add_clips", "args": {"clips": [{"path": media["video"]}]}},
            {"id": "cut", "tool": "split_segment", "args": {"segment": "$clip.segments[0].id", "at": [1, 2]}},
            {"tool": "delete_segments", "args": {"segments": ["$cut.segments[1].id"]}},
            {"tool": "add_text", "args": {"text": "$5 off", "start": 0, "duration": 1}},
            {"tool": "fade_segment", "args": {"segment": "$clip.segments[0].id", "fade_in": 0.5}},
        ]}))
        later = await client.call_tool("batch", {"project": "Refs", "edits": [
            {"tool": "set_volume", "args": {"segment": "$new.segments[0].id", "volume": 0}},
            {"id": "new", "tool": "add_clips", "args": {"clips": [{"path": media["video"]}]}}]})
        missing = await client.call_tool("batch", {"project": "Refs", "edits": [
            {"id": "new", "tool": "add_clips", "args": {"clips": [{"path": media["video"]}]}},
            {"tool": "set_volume", "args": {"segment": "$new.segments[4].id", "volume": 0}}]})
        twice = await client.call_tool("batch", {"project": "Refs", "edits": [
            {"id": "a", "tool": "set_canvas", "args": {"width": 100, "height": 100}},
            {"id": "a", "tool": "set_canvas", "args": {"width": 200, "height": 200}}]})
        return done, later, missing, twice

    done, later, missing, twice = run(scenario)
    assert done["saved"] and [step.get("id") for step in done["steps"]] == ["clip", "cut", None, None, None]
    project = Project.open("Refs")
    assert spans(project, "video") == [(0, 1), (1, 3)]  # the middle second went, in one undo step
    assert text_on(project, segments(project, "text")[0]) == "$5 off"  # a price is not a reference
    assert segments(project)[0]["common_keyframes"]
    assert later.is_error and "comes later" in later.content[0].text
    assert missing.is_error and "segments[0..0]" in missing.content[0].text
    assert twice.is_error and "same id" in twice.content[0].text
    project.undo()
    assert Project.open("Refs").duration_us() == 0


def test_a_dry_run_shows_the_result_and_saves_nothing(drafts, media):
    async def scenario(client):
        payload(await client.call_tool("create_project", {"name": "Try"}))
        payload(await client.call_tool("add_clips", {"project": "Try", "clips": [{"path": media["video"]}]}))
        tried = payload(await client.call_tool("batch", {"project": "Try", "dry_run": True, "edits": [
            {"tool": "add_text", "args": {"text": "way off", "start": 0, "duration": 1, "x": 3}},
            {"tool": "cut_range", "args": {"start": 1, "end": 2}}]}))
        after = payload(await client.call_tool("get_timeline", {"project": "Try"}))
        payload(await client.call_tool("set_canvas", {"project": "Try", "width": 1080, "height": 1920}))
        return tried, after

    tried, after = run(scenario)  # the last call shows the project was let go again
    assert tried["saved"] is False and tried["duration"] == 3
    assert any("outside the frame" in line for line in tried["check"]["warnings"])
    assert after["duration"] == 4 and [t["type"] for t in after["tracks"]] == ["video"]
    assert backups("Try") == 2  # the clip and the frame size; the dry run stored nothing


def test_a_cancelled_batch_lets_the_project_go(drafts):
    Project.create("Demo", 1920, 1080, 30)
    session = draft.Session("Demo")
    session.abort()
    session.abort()  # twice is harmless
    with draft.editing("Demo"):
        pass


def test_misspelt_and_impossible_arguments_are_refused(drafts, media):
    async def scenario(client):
        payload(await client.call_tool("create_project", {"name": "Strict"}))
        added = payload(await client.call_tool("add_clips", {"project": "Strict", "clips": [{"path": media["video"]}]}))
        seg = added["segments"][0]["id"]
        return [await client.call_tool(tool, {"project": "Strict", **arguments}) for tool, arguments in (
            ("add_clips", {"clips": [{"path": media["video"], "source_strat": 2}]}),
            ("set_transform", {"segment": seg, "x": "NaN"}),
            ("trim_segment", {"segment": seg, "source_end": 3, "duration": 1}),
            ("delete_segments", {"segments": []}),
            ("set_transform", {"segment": seg}),
            ("set_transform", {"segment": seg, "fit": "fill", "scale": 2}),
        )]

    results = run(scenario)
    assert all(result.is_error for result in results), [r.content[0].text for r in results]
    assert "source_strat" in results[0].content[0].text
    assert "not a real number" in results[1].content[0].text
    project = Project.open("Strict")
    assert len(segments(project)) == 1 and segments(project)[0]["clip"]["transform"]["x"] == 0.0
    assert b"NaN" not in (drafts / "Strict" / "draft_content.json").read_bytes()


# ----------------------------------------------------------------------------- saving

def backups(name: str) -> int:
    return len(list((data_dir() / "backups" / name).glob("*.json.gz")))


def test_an_edit_that_changes_nothing_spends_no_undo_step(drafts, media):
    project = Project.create("Demo", 1920, 1080, 30)
    seg = project.add_clip(media["video"])
    assert project.save() is True
    again = Project.open("Demo")
    again.set_volume(seg["id"], volume=1.0)
    assert again.save() is False and backups("Demo") == 1

    async def scenario(client):
        return payload(await client.call_tool("set_volume", {"project": "Demo", "segment": seg["id"][:8], "volume": 1}))
    assert "unchanged" in run(scenario) and backups("Demo") == 1


def test_a_project_saved_by_capcut_meanwhile_is_not_written_over(drafts, media):
    project = Project.create("Demo", 1920, 1080, 30)
    project.add_clip(media["video"])
    project.save()

    slow = Project.open("Demo")          # say, a transcription that takes minutes
    slow.add_text("captions", start=0, duration=1)
    theirs = Project.open("Demo")        # meanwhile the user works in CapCut and closes it
    theirs.add_text("typed in CapCut", start=2, duration=1)
    theirs._normalise()
    for file in draft._content_files(theirs.folder):
        draft._write_json(file, theirs.content)
        os.utime(file, ns=(time.time_ns() + 5_000_000_000,) * 2)

    with pytest.raises(CapCutError, match="changed on disk"):
        slow.save()
    assert [text_on(p, s) for p in [Project.open("Demo")] for s in segments(p, "text")] == ["typed in CapCut"]


def test_undo_notices_restyling_done_in_capcut(drafts):
    def restyle(project):
        schema.apply_text_style(project.materials["texts"][0], color="#FF0000")

    def resize(project):
        project.content["canvas_config"].update(width=1080, height=1920)

    def reanimate(project):
        project.track("text", 0)["segments"][0]["common_keyframes"][0]["keyframe_list"][1]["values"] = [0.9]

    for change in (restyle, resize, reanimate):
        name = change.__name__
        project = Project.create(name, 1920, 1080, 30)
        title = project.add_text("Title", start=0, duration=2)
        project.set_keyframes(title["id"], "x", [(0, 0.0), (1, 0.5)])
        project.save()
        project.set_transform(title["id"], y=0.5)
        project.save()
        assert not Project.open(name).changed_outside()
        fresh = Project.open(name)
        change(fresh)
        for file in draft._content_files(fresh.folder):
            draft._write_json(file, fresh.content)
        assert Project.open(name).changed_outside(), name
        assert Project.open(name).undo()["changed_in_capcut"]


def test_a_checkpoint_the_user_named_auto_something_is_kept(drafts):
    project = Project.create("Demo", 1920, 1080, 30)
    project.add_text("x", start=0, duration=1)
    project.save()
    project.save_checkpoint("auto captions")
    folder = data_dir() / "backups" / "Demo" / "checkpoints"
    tag = draft._id_tag(project.content)
    source = next(folder.iterdir())
    for number in range(draft.MAX_AUTO_CHECKPOINTS + 3):
        (folder / f"auto before-undo 20260101-0000{number:02d}.{tag}.json.gz").write_bytes(source.read_bytes())
    project.add_text("y", start=2, duration=1)
    project.save()
    for file in draft._content_files(project.folder):  # the user edits in CapCut, then an undo
        content = json.loads(file.read_text("utf-8"))
        content["canvas_config"]["width"] = 999
        draft._write_json(file, content)
    assert Project.open("Demo").undo()["changed_in_capcut"]
    names = [c["name"] for c in Project.open("Demo").checkpoints()]
    assert "auto captions" in names
    assert sum(1 for name in names if name.startswith("auto before-undo")) == draft.MAX_AUTO_CHECKPOINTS


def test_saving_a_checkpoint_again_replaces_it(drafts):
    project = Project.create("Demo", 1920, 1080, 30)
    project.save_checkpoint("Before Captions")
    project.add_text("x", start=0, duration=1)
    project.save()
    Project.open("Demo").save_checkpoint("before captions")
    assert len(Project.open("Demo").checkpoints()) == 1
    Project.open("Demo").restore_checkpoint("BEFORE CAPTIONS")
    assert len(Project.open("Demo").materials["texts"]) == 1


def test_a_copied_project_keeps_capcuts_mirror_files_its_own(drafts):
    project = Project.create("Original", 1920, 1080, 30)
    project.add_text("x", start=0, duration=1)
    project.save()
    nested = next((drafts / "Original" / "Timelines").glob("*/draft_content.json")).parent
    for place in (drafts / "Original", nested):  # as CapCut 8.3 and 9.8 leave them
        (place / "template-2.tmp").write_bytes((drafts / "Original" / "draft_content.json").read_bytes())

    copy = Project.duplicate("Original", "Copy")
    copy.add_text("only in the copy", start=2, duration=1)
    copy.save()
    current = (drafts / "Copy" / "draft_content.json").read_bytes()
    mirrors = [drafts / "Copy" / "template-2.tmp",
               next((drafts / "Copy" / "Timelines").glob("*/template-2.tmp"))]
    assert all(mirror.read_bytes() == current for mirror in mirrors)
    assert json.loads(current)["id"] != project.content["id"]
