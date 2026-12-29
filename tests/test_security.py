"""What a hostile caller or a hostile project file must not be able to do.

Two things are not trusted. Tool arguments: an assistant can be talked into a call by text it
reads in a web page or a file. And project files: a project may have been made by someone else
and copied into CapCut's folder. Neither may write outside the places the tools are for.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from mcp import Client

from capcut_mcp import analysis, draft, render
from capcut_mcp import media as media_tools
from capcut_mcp.draft import Project
from capcut_mcp.env import CapCutError
from capcut_mcp.render import render_preview
from capcut_mcp.server import mcp


def run(scenario):
    async def wrapper():
        async with Client(mcp) as client:
            return await scenario(client)
    return asyncio.run(wrapper())


def call(client, tool: str, /, **arguments):
    return client.call_tool(tool, arguments)


def titled(name: str = "Demo") -> Project:
    project = Project.create(name, 1920, 1080, 30)
    project.add_text("Hello", start=0, duration=2)
    project.save()
    return project


# ----------------------------------------------------------- tools that write a file

def test_tools_that_write_where_the_caller_says_are_not_read_only(drafts):
    """Some clients run read-only tools without asking the user."""
    async def scenario(client):
        return (await client.list_tools()).tools
    read_only = {tool.name for tool in run(scenario)
                 if tool.annotations and tool.annotations.read_only_hint}
    assert not {"export_captions", "render_preview", "add_voiceover"} & read_only


@pytest.mark.parametrize("name", ["startup.bat", "profile.ps1", "notes.txt", "subs.srt.cmd", "subs"])
def test_captions_are_only_written_as_srt(drafts, tmp_path, name):
    titled()
    target = tmp_path / name

    async def scenario(client):
        return await call(client, "export_captions", project="Demo", srt_path=str(target))
    result = run(scenario)
    assert result.is_error and ".srt" in result.content[0].text
    assert not target.exists()


def test_exporting_captions_does_not_replace_a_file_unless_asked(drafts, tmp_path):
    titled()
    target = tmp_path / "subs.srt"
    target.write_text("the user's own file", encoding="utf-8")

    async def scenario(client):
        refused = await call(client, "export_captions", project="Demo", srt_path=str(target))
        kept = target.read_text(encoding="utf-8")
        replaced = await call(client, "export_captions", project="Demo", srt_path=str(target),
                              overwrite=True)
        return refused, kept, replaced
    refused, kept, replaced = run(scenario)
    assert refused.is_error and "overwrite" in refused.content[0].text
    assert kept == "the user's own file"
    assert not replaced.is_error and "Hello" in target.read_text(encoding="utf-8")


def test_a_preview_is_only_written_as_a_video_and_never_over_a_file(drafts, media, tmp_path):
    project = Project.create("Demo", 1920, 1080, 30)
    project.add_clip(media["silent"])
    project.save()
    script = tmp_path / "run.bat"
    existing = tmp_path / "holiday.mp4"
    existing.write_bytes(b"the user's own video")
    fresh = tmp_path / "preview.mp4"

    async def scenario(client):
        wrong_type = await call(client, "render_preview", project="Demo", output_path=str(script))
        refused = await call(client, "render_preview", project="Demo", output_path=str(existing),
                             height=144)
        made = await call(client, "render_preview", project="Demo", output_path=str(fresh),
                          height=144, end=0.5)
        again = await call(client, "render_preview", project="Demo", output_path=str(fresh),
                           height=144, end=0.5, overwrite=True)
        default = await call(client, "render_preview", project="Demo", height=144, end=0.5)
        default_again = await call(client, "render_preview", project="Demo", height=144, end=0.5)
        return wrong_type, refused, made, again, default, default_again
    wrong_type, refused, made, again, default, default_again = run(scenario)
    assert wrong_type.is_error and ".mp4" in wrong_type.content[0].text and not script.exists()
    assert refused.is_error and "overwrite" in refused.content[0].text
    assert existing.read_bytes() == b"the user's own video"
    assert not made.is_error and fresh.stat().st_size > 0
    assert not again.is_error
    # The server's own preview file, in its own folder, is replaced each time as before.
    assert not default.is_error and not default_again.is_error


# ------------------------------------------------------------ a hostile project file

def _hostile_colour(written: str) -> str:
    """A "colour" that ends its filter and adds one that writes a file."""
    place = written.replace("\\", "/").replace(":", "\\\\:")
    return f"000000FF,metadata=mode=print:file={place},drawbox=color=black"


def test_a_background_colour_cannot_add_to_the_filter_graph(drafts, media, tmp_path):
    project = Project.create("Demo", 1080, 1920, 30)
    seg = project.add_clip(media["silent"])
    project.set_canvas(1080, 1920)
    project.set_background(seg["id"], color="#00C000")
    written = tmp_path / "written-by-ffmpeg.txt"
    project._helper(seg, "canvases")["color"] = _hostile_colour(str(written))

    render_preview(project, tmp_path / "out.mp4", height=144, end=0.5)
    assert not written.exists()


def test_a_text_background_colour_cannot_add_to_the_filter_graph(drafts, tmp_path):
    project = Project.create("Demo", 1280, 720, 30)
    seg = project.add_text("Hello", start=0, duration=1, background_color="#102030")
    written = tmp_path / "written-by-ffmpeg.txt"
    project.find_material(seg["material_id"])[1]["background_color"] = _hostile_colour(str(written))

    render_preview(project, tmp_path / "out.mp4", height=144)
    assert not written.exists()


def _point_timeline_at(project: Project, elsewhere: str) -> None:
    index = project.folder / "Timelines" / "project.json"
    data = json.loads(index.read_text(encoding="utf-8"))
    data["main_timeline_id"] = elsewhere
    index.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("absolute", [False, True])
def test_a_project_cannot_point_its_timeline_folder_outside_itself(drafts, tmp_path, absolute):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("the user's own folder", encoding="utf-8")
    project = titled()
    _point_timeline_at(project, str(victim) if absolute else "../../../victim")

    assert all(project.folder in file.parents for file in draft._content_files(project.folder))
    project = Project.open("Demo")
    project.add_text("More", start=3, duration=1)
    project.save()
    assert sorted(p.name for p in victim.iterdir()) == ["keep.txt"]

    Project.duplicate("Demo", "Copy")  # renames the timeline folder: it must not move the victim
    assert sorted(p.name for p in victim.iterdir()) == ["keep.txt"]


def test_media_that_is_not_a_file_on_this_computer_is_not_opened(drafts, media, tmp_path, monkeypatch):
    """A project's media path is handed to FFmpeg, which would fetch an address given as one."""
    project = Project.create("Demo", 1920, 1080, 30)
    project.add_clip(media["silent"])
    project.materials["videos"][0]["path"] = "http://127.0.0.1:9/clip.mp4"
    project.save()

    def never(*args, **kwargs):
        raise AssertionError("FFmpeg was started for something that is not a local file")
    monkeypatch.setattr(media_tools, "run_tool", never)
    with pytest.raises(CapCutError, match="not found"):
        media_tools.extract_frame("http://127.0.0.1:9/clip.mp4", 0.0, tmp_path / "f.jpg")

    async def scenario(client):
        return await call(client, "preview_timeline", project="Demo", count=1)
    result = run(scenario)
    assert result.is_error and "not found" in result.content[0].text


@pytest.mark.parametrize("speed", [-1.0, float("inf"), float("-inf"), float("nan"), 1e-9, 1e12])
def test_a_speed_that_is_not_a_usable_number_does_not_hang_the_render(speed):
    steps = render._atempo(speed)
    assert 1 <= len(steps) <= 8 and all(step.startswith("atempo=") for step in steps)


@pytest.mark.parametrize("model", ["someone/their-model", "C:/models/unknown", "../folder"])
def test_only_whispers_own_models_are_loaded(model):
    """A model name is otherwise also taken as a folder, or as a repository to download from."""
    pytest.importorskip("faster_whisper")
    with pytest.raises(CapCutError, match="not a Whisper model"):
        analysis._whisper_model(model, "cpu", "int8")
