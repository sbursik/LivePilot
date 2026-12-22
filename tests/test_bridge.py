"""End-to-end test: MCP-side LiveConnection -> socket -> Remote Script -> fake Live song."""
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "remote_script"))
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(Path(__file__).parent))

import fake_live  # noqa: E402

fake_live.install()

from LivePilot import control_surface  # noqa: E402
from livepilot import music  # noqa: E402
from livepilot.connection import LiveConnection, LiveError  # noqa: E402

TEST_PORT = 19877


@pytest.fixture()
def live():
    control_surface.PORT = TEST_PORT
    surface = control_surface.LivePilot(None)
    stop = threading.Event()

    def main_thread():
        while not stop.is_set():
            surface.update_display()
            time.sleep(0.005)

    pump = threading.Thread(target=main_thread, daemon=True)
    pump.start()
    conn = LiveConnection(port=TEST_PORT, timeout=5)
    yield conn, surface.song()
    conn.close()
    stop.set()
    surface.disconnect()
    time.sleep(1.1)  # let the accept loop notice the closed socket


def test_session_info_and_tempo(live):
    conn, song = live
    assert conn.send("set_tempo", bpm=128)["tempo"] == 128
    info = conn.send("get_session_info")
    assert info["tempo"] == 128
    assert info["tracks"][0]["name"] == "1-MIDI"


def test_unknown_command_and_bad_index(live):
    conn, _ = live
    with pytest.raises(LiveError, match="unknown command"):
        conn.send("nope")
    with pytest.raises(LiveError, match="out of range"):
        conn.send("get_track_info", track_index=5)


def test_clip_notes_roundtrip(live):
    conn, song = live
    conn.send("create_midi_track", name="Drums")
    conn.send("create_clip", track_index=1, slot_index=0, length=4)
    notes = music.drum_pattern("house", bars=1, seed=1)
    assert conn.send("add_notes", track_index=1, slot_index=0, notes=notes)["added"] == len(notes)
    got = conn.send("get_notes", track_index=1, slot_index=0)["notes"]
    assert len(got) == len(notes)
    assert sum(1 for n in got if n["pitch"] == 36) == 4

    conn.send("transpose_notes", track_index=1, slot_index=0, semitones=12, pitch=36)
    got = conn.send("get_notes", track_index=1, slot_index=0)["notes"]
    assert sum(1 for n in got if n["pitch"] == 48) == 4


def test_quantize(live):
    conn, _ = live
    conn.send("create_clip", track_index=0, slot_index=0, length=4)
    conn.send("add_notes", track_index=0, slot_index=0,
              notes=[{"pitch": 60, "start": 0.27, "duration": 0.2}, {"pitch": 62, "start": 1.1, "duration": 0.5}])
    conn.send("quantize_notes", track_index=0, slot_index=0, grid=0.25, amount=1.0)
    starts = [n["start"] for n in conn.send("get_notes", track_index=0, slot_index=0)["notes"]]
    assert starts == [0.25, 1.0]


def test_volume_db(live):
    conn, song = live
    result = conn.send("set_track_volume", track_index=0, db=-6.0)
    assert result["volume"] == "-6.0 dB"


def test_music_helpers():
    assert music.note_number("C", 3) == 60
    assert music.note_number("A", 1) == 45
    chords = music.chord_progression("C", "major", [1, 4], sevenths=False)
    assert [n["pitch"] for n in chords[:3]] == [60, 64, 67]
    assert [n["pitch"] for n in chords[3:]] == [65, 69, 72]
    bass = music.bassline("A", "minor", bars=2, style="root_eighths")
    assert len(bass) == 16 and bass[0]["pitch"] == 45


def test_song_key(live):
    conn, song = live
    key = conn.send("set_song_key", root_note=5, scale_name="Minor", scale_mode=True)
    assert key["root"] == "F" and key["scale"] == "Minor" and song.scale_mode is True
    assert conn.send("get_session_info")["key"]["root"] == "F"


def test_search_finds_plugin_despite_huge_sample_library(live):
    conn, _ = live
    found = conn.send("search_browser", query="serum 2")["results"]
    assert found[0]["name"] == "Serum 2" and found[0]["rank"] == 0 and found[0]["category"] == "plugins"
    # A preset that merely contains the word ranks below the exact plugin match.
    names = [r["name"] for r in conn.send("search_browser", query="serum")["results"]]
    assert names[0] == "Serum 2" and "Serum Bass Lead.adv" in names
    assert conn.send("search_browser", query="808 core kit")["results"][0]["rank"] == 0


def test_tech_house_patterns():
    drums = music.drum_pattern("tech_house", bars=4, variation=0.5, seed=3)
    kicks = sorted(n["start"] for n in drums if n["pitch"] == music.DRUMS["kick"])
    assert kicks == [float(b) for b in range(16)]  # kick is never varied away
    bar1 = {(n["pitch"], n["start"]) for n in drums if n["start"] < 4}
    bar2 = {(n["pitch"], n["start"] - 4) for n in drums if 4 <= n["start"] < 8}
    assert bar1 != bar2  # variation changed the answering bar

    bass = music.bassline("F", "minor", bars=2, style="tech_house", seed=1)
    assert all(n["start"] % 1 != 0 for n in bass)  # stays off the kick
    assert {n["pitch"] % 12 for n in bass} <= {5, 0}  # F root and its fifth C

    stabs = music.chord_progression("F", "minor", [1], beats_per_chord=4, rhythm="offbeat_stabs")
    assert len(stabs) == 5 * 3 and stabs[0]["pitch"] == 65


def test_arrangement_clips(live):
    conn, song = live
    track = song.tracks[0]
    # Live doesn't promise any order; indices must follow start time.
    late, early = fake_live.FakeClip(8, start_time=32.0), fake_live.FakeClip(4, start_time=0.0)
    late.name, early.name = "Drop", "Intro"
    track.arrangement_clips = [late, early]

    listing = conn.send("get_arrangement_clips")
    assert [(c["track_index"], c["arrangement_clip_index"], c["name"]) for c in listing] == [
        (0, 0, "Intro"), (0, 1, "Drop")]
    assert conn.send("get_track_info", track_index=0)["arrangement_clips"][1]["name"] == "Drop"

    info = conn.send("get_clip_info", track_index=0, arrangement_clip_index=1)
    assert info["start_time"] == 32.0 and info["end_time"] == 40.0

    conn.send("add_notes", track_index=0, arrangement_clip_index=1,
              notes=[{"pitch": 60, "start": 0.3, "duration": 0.5}])
    conn.send("quantize_notes", track_index=0, arrangement_clip_index=1, grid=0.25)
    assert conn.send("get_notes", track_index=0, arrangement_clip_index=1)["notes"][0]["start"] == 0.25
    assert early.notes == []  # the other clip was untouched

    conn.send("set_clip_muted", track_index=0, arrangement_clip_index=0, muted=True)
    assert early.muted is True
    assert conn.send("delete_arrangement_clip", track_index=0, arrangement_clip_index=0)["deleted"] == "Intro"
    assert track.arrangement_clips == [late]

    with pytest.raises(LiveError, match="out of range"):
        conn.send("get_clip_info", track_index=0, arrangement_clip_index=5)
    with pytest.raises(LiveError, match="pass slot_index"):
        conn.send("get_notes", track_index=0)


def test_arrangement_listing_skips_group_tracks(live):
    conn, song = live
    song.tracks.insert(0, fake_live.FakeGroupTrack("Drums Group"))
    clip = fake_live.FakeClip(4, start_time=0.0)
    clip.name = "Vox"
    song.tracks[1].arrangement_clips = [clip]

    listing = conn.send("get_arrangement_clips")
    assert [(c["track_index"], c["track"], c["name"]) for c in listing] == [(1, "1-MIDI", "Vox")]
    assert conn.send("get_arrangement_clips", track_index=0) == []
    assert conn.send("get_track_info", track_index=0)["arrangement_clips"] == []
    with pytest.raises(LiveError, match="out of range"):
        conn.send("get_clip_info", track_index=0, arrangement_clip_index=0)


@pytest.mark.parametrize("tool,args", [
    ("get_arrangement_clips", {}), ("get_devices", {"track_index": 0}),
    ("browse", {"category": "drums"}), ("manage_locator", {"action": "list"}),
    ("raw_command", {"command": "get_locators"}),
])
def test_list_results_arrive_as_one_block(monkeypatch, tool, args):
    # MCP turns a returned list into one content block per item, so tools must wrap lists.
    import asyncio
    from livepilot import server

    rows = [{"name": "a"}, {"name": "b"}, {"name": "c"}]
    monkeypatch.setattr(server, "_send", lambda cmd, **p: rows)
    monkeypatch.setattr(server.live, "send", lambda cmd, **p: rows)
    result = asyncio.run(server.mcp.call_tool(tool, args))
    assert len(result.content) == 1


def test_live_errors_reach_the_client(monkeypatch):
    # MCP replaces the message of any exception that isn't a ToolError with a generic one.
    import asyncio
    from livepilot import server
    from mcp.server.mcpserver.exceptions import ToolError

    def fail(cmd, **p):
        raise LiveError("track 9 out of range")

    monkeypatch.setattr(server.live, "send", fail)
    with pytest.raises(ToolError, match="track 9 out of range"):
        asyncio.run(server.mcp.call_tool("get_session_info", {}))


def test_analyser_tools_end_to_end(live, monkeypatch, tmp_path):
    """MCP tool -> socket -> fake Live for clip lookups -> analyser on real files."""
    import asyncio
    import json

    import numpy as np
    import soundfile as sf
    from livepilot import server

    conn, song = live
    monkeypatch.setattr(server, "live", conn)
    sr = 44100
    t = np.arange(4 * sr) / sr
    vocal_path, hats_path = str(tmp_path / "vocal.wav"), str(tmp_path / "hats.wav")
    sf.write(vocal_path, 0.3 * np.sin(2 * np.pi * 330 * t), sr)
    sf.write(hats_path, 0.05 * np.random.default_rng(0).standard_normal(len(t)) * (np.sin(2 * np.pi * 8 * t) > 0.9), sr)

    class AudioClip(fake_live.FakeClip):
        is_midi_clip, is_audio_clip = False, True
        gain_display_string, pitch_coarse, pitch_fine, warping, warp_mode, warp_markers = "0.0 dB", 0, 0.0, False, 0, []

    audio = fake_live.FakeTrack("Vox")
    audio.has_midi_input, audio.has_audio_input = False, True
    audio.clip_slots[0].clip = AudioClip(8)
    audio.clip_slots[0].clip.name, audio.clip_slots[0].clip.file_path = "Lead", vocal_path
    song.tracks.append(audio)  # track 1; track 0 is the fake MIDI track

    def call(tool, args):
        result = asyncio.run(server.mcp.call_tool(tool, args))
        assert len(result.content) == 1
        return json.loads(result.content[0].text)

    clip = call("analyze_clip", {"track_index": 1, "slot_index": 0})
    assert clip["clip"]["region"]["description"].startswith("whole file") and clip["spectrum"]["bands"]

    # The MIDI track makes sound only where it has active Arrangement clips.
    midi = song.tracks[0]
    assert "not_measured" not in call("analyze_frequency_space", {})
    midi.arrangement_clips = [fake_live.FakeClip(8, 0.0), fake_live.FakeClip(8, 8.0), fake_live.FakeClip(16, 32.0)]
    midi.arrangement_clips[2].muted = True
    space = call("analyze_frequency_space", {})
    assert space["files"] == 1 and space["not_measured"] == [{"track": "1-MIDI", "beats": [[0.0, 16.0]]}]

    ranked = call("score_samples", {"candidate_paths": [hats_path, vocal_path]})
    assert ranked["context_files"] == 1 and "warning" in ranked
    assert ranked["ranked"][0]["file"] == hats_path  # fills space the vocal leaves open

    song.tracks[0].clip_slots[0].create_clip(4)
    assert "MIDI clip" in call("analyze_clip", {"track_index": 0, "slot_index": 0})["error"]


def test_locators_land_where_asked_not_at_the_old_playhead(live):
    conn, song = live
    song._song_time = 8.0  # playhead somewhere else, as in a real session

    added = conn.send("add_locator", time=32.0, name="Drop")
    assert added["name"] == "Drop" and added["time"] == 32.0
    conn.send("add_locator", time=0.0, name="Intro")
    conn.send("add_locator", time=64.0, name="Outro")
    listing = conn.send("get_locators")
    assert [(c["time"], c["name"]) for c in listing] == [(0.0, "Intro"), (32.0, "Drop"), (64.0, "Outro")]
    assert conn.send("get_session_info")["song_time"] == 8.0  # playhead restored

    # Live keeps cues in its own order; every listing must use the same time-ordered indices.
    song.cue_points.reverse()
    assert conn.send("get_session_info")["locators"] == conn.send("get_locators")
    assert conn.send("get_session_info")["locators"][0]["name"] == "Intro"

    # Adding where one exists renames it instead of toggling it away.
    assert conn.send("add_locator", time=32.0, name="Drop 1")["existing"] is True

    deleted = conn.send("delete_locator", index=1)
    assert deleted["deleted"] == "Drop 1"
    assert [c["name"] for c in deleted["locators"]] == ["Intro", "Outro"]

    conn.send("rename_locator", index=1, name="End")
    assert [c["name"] for c in conn.send("get_locators")] == ["Intro", "End"]

    song.is_playing = True
    with pytest.raises(LiveError, match="stop playback first"):
        conn.send("add_locator", time=16.0)
    assert len(song.cue_points) == 2


def test_back_to_back_locators_restore_the_playhead_when_live_is_slow(live):
    conn, song = live
    song.playhead_lag = 3  # Live hasn't applied the restore by the time the next command reads it
    for i, time in enumerate((32.0, 64.0, 96.0, 128.0)):
        conn.send("add_locator", time=time, name="L%d" % i)
    conn.send("delete_locator", index=0)
    assert conn.send("get_session_info")["song_time"] == 0.0
    assert conn.send("set_song_time", beats=48.0)["song_time"] == 48.0


def test_other_clients_still_complete_during_a_multi_tick_command(live):
    """A command from a second client queues behind add_locator and still completes (no deadlock)."""
    conn, song = live
    other = LiveConnection(port=TEST_PORT, timeout=5)
    results = {}

    def add():
        results["add"] = conn.send("add_locator", time=48.0, name="Break")

    worker = threading.Thread(target=add)
    worker.start()
    tempo = other.send("set_tempo", bpm=130)
    worker.join()
    other.close()
    assert results["add"]["time"] == 48.0 and tempo["tempo"] == 130


def test_continuous_parameters_by_display_value(live):
    conn, song = live
    eq = fake_live.FakeDevice("EQ Eight", [fake_live.FakeParam("1 Frequency A", 0.5, kind="freq"),
                                           fake_live.FakeParam("Release", 0.5, kind="time"),
                                           fake_live.FakeParam("1 Resonance A", 0.5, kind="plain")])
    song.tracks[0].devices.append(eq)

    def show(param, text):
        return conn.send("set_device_parameter", track_index=0, device_index=0, parameter=param,
                         display_value=text)["display"]

    assert show("Frequency", "350 Hz") == "350 Hz"
    assert show("Frequency", "2.5 kHz") == "2.50 kHz"
    assert show("Frequency", "1200 Hz") == "1.20 kHz"  # crosses the Hz/kHz display switch
    assert show("Release", "150 ms") == "150.0 ms"
    assert show("Release", "1.5 s") == "1.50 s"
    assert show("Resonance", "0.71") == "0.71"  # no unit
    with pytest.raises(LiveError, match="not '-18 dB'"):
        show("Frequency", "-18 dB")
    with pytest.raises(LiveError, match="can't read"):
        show("Frequency", "bright")


def test_load_at_position_and_move_device(live, monkeypatch):
    import Live
    conn, song = live
    track = song.tracks[0]
    track.devices[:] = [fake_live.FakeDevice("Ozone 11")]
    browser = Live.Application.get_application().browser
    monkeypatch.setattr(browser, "load_item",
                        lambda item: song.view.selected_track.devices.append(fake_live.FakeDevice(item.name)))
    conn.send("search_browser", query="EQ Eight", category="audio_effects")
    loaded = conn.send("load_browser_item", uri="query:EQ Eight", track_index=0, position=0)
    assert loaded["devices"] == ["EQ Eight", "Ozone 11"]
    moved = conn.send("move_device", track_index=0, device_index=0, position=1)
    assert moved["devices"] == ["Ozone 11", "EQ Eight"]
    track.devices.append(fake_live.FakeDevice("Utility"))
    moved = conn.send("move_device", track_index=0, device_index=0, position=1)
    assert moved["devices"] == ["EQ Eight", "Ozone 11", "Utility"]
    moved = conn.send("move_device", track_index=0, device_index=2, position=0)
    assert moved["devices"] == ["Utility", "EQ Eight", "Ozone 11"]


class WarpableClip(fake_live.FakeClip):
    """An audio clip with Live's warp-marker rules."""
    is_midi_clip, is_audio_clip = False, True
    gain_display_string, pitch_coarse, pitch_fine, warp_mode = "0.0 dB", 0, 0.0, 0
    sample_rate = 48000

    def __init__(self, seconds=217.5, markers=((0.0, 0.0), (478.5, 217.5))):
        super().__init__(seconds * 132 / 60)
        self.sample_length = 48000 * seconds
        self.looping, self.warping = False, False
        # By default what Live gives an unwarped 217.5 s file in a 132 BPM set once warping is on.
        self.real_markers = [fake_live.types.SimpleNamespace(beat_time=b, sample_time=s) for b, s in markers]

    @property
    def warp_markers(self):
        # Like Live, list an unremovable marker 1/32 beat after the last real one.
        last = max(self.real_markers, key=lambda m: m.beat_time)
        return self.real_markers + [fake_live.types.SimpleNamespace(
            beat_time=last.beat_time + 0.03125, sample_time=last.sample_time + 0.03125 * 60 / 132)]

    def add_warp_marker(self, m):
        # Live refuses a marker on the file's last sample or past it, on an existing beat, or one
        # that runs backwards against a neighbour.
        if m.sample_time >= self.sample_length / self.sample_rate:
            raise RuntimeError("Warp marker sample time is out of range.")
        for other in self.real_markers:
            if other.beat_time == m.beat_time or (other.beat_time - m.beat_time) * (other.sample_time - m.sample_time) < 0:
                raise RuntimeError("invalid warp marker")
        self.real_markers.append(m)

    def remove_warp_marker(self, beat_time):
        if not any(m.beat_time == beat_time for m in self.real_markers):
            raise RuntimeError("no warp marker at %s" % beat_time)
        if len(self.real_markers) == 1:
            raise RuntimeError("a warped clip keeps one marker")
        self.real_markers = [m for m in self.real_markers if m.beat_time != beat_time]


def test_source_bpm_warps_whole_file_at_that_tempo(live):
    conn, song = live
    clip = WarpableClip()
    song.tracks[0].clip_slots[0].clip = clip
    result = conn.send("set_audio_clip_properties", track_index=0, slot_index=0, source_bpm=128)
    assert result["warping"] is True
    # The end marker sits 1 ms before the file's last sample, which Live refuses.
    (b0, s0), (b1, s1) = [(m.beat_time, m.sample_time) for m in clip.real_markers]
    assert (b0, s0) == (0.0, 0.0) and s1 == pytest.approx(217.499) and b1 == pytest.approx(217.499 * 128 / 60)
    assert clip.end_marker == clip.loop_end == b1


def test_warp_markers_replace_the_clips_own(live):
    conn, song = live
    # Live's auto-warp left markers that cross the new ones, and its first marker sits on beat 0
    # where the new bar 1 needs a later sample.
    clip = WarpableClip(10.0, ((0.0, 0.0), (8.0, 3.9), (21.0, 10.0)))
    song.tracks[0].arrangement_clips = [clip]
    markers = [{"beat_time": 0.0, "sample_time": 0.17}, {"beat_time": 4.0, "sample_time": 2.03},
               {"beat_time": 8.0, "sample_time": 3.88}, {"beat_time": 21.2, "sample_time": 9.999}]
    r = conn.send("set_warp_markers", track_index=0, arrangement_clip_index=0, markers=markers, warp_mode=6)
    assert r["matches"] and r["markers"] == 4 and r["warp_mode"] == 6 and r["warping"]
    assert sorted((m.beat_time, m.sample_time) for m in clip.real_markers) == [
        (m["beat_time"], m["sample_time"]) for m in markers]
    assert clip.end_marker == clip.loop_end == 21.2
    with pytest.raises(LiveError, match="rising"):
        conn.send("set_warp_markers", track_index=0, arrangement_clip_index=0,
                  markers=[{"beat_time": 0, "sample_time": 1.0}, {"beat_time": 4, "sample_time": 0.5}])


def test_copy_clip_to_a_slot_on_the_same_track(live, monkeypatch):
    import asyncio
    from livepilot import server

    conn, song = live
    monkeypatch.setattr(server, "live", conn)
    track = song.tracks[0]
    track.clip_slots[0].create_clip(8)
    asyncio.run(server.mcp.call_tool("duplicate_clip", {"track_index": 0, "slot_index": 0, "target_slot_index": 3}))
    assert track.clip_slots[3].has_clip and not track.clip_slots[1].has_clip


def test_markers_on_an_unlooped_clip_set_its_region(live):
    conn, song = live
    song.tracks[0].clip_slots[0].create_clip(464)
    clip = song.tracks[0].clip_slots[0].clip
    clip.looping = False
    result = conn.send("set_clip_loop", track_index=0, slot_index=0, start_marker=32, end_marker=192)
    assert (result["loop_start"], result["loop_end"]) == (32.0, 192.0)
    assert (result["start_marker"], result["end_marker"]) == (32.0, 192.0)


def test_menu_entries_match_by_number_or_prefix(live):
    conn, song = live
    song.tracks[0].devices.append(fake_live.live_device("Glue Compressor"))

    def show(param, text):
        return conn.send("set_device_parameter", track_index=0, device_index=0, parameter=param,
                         display_value=text)["display"]

    assert show("Ratio", "2:1") == "2"
    assert show("Attack", "10 ms") == "10"
    assert show("Attack", "0.30") == ".3"
    assert show("Release", "Auto") == "A"
    assert show("Release", "0.6") == ".6"
    with pytest.raises(LiveError, match="not in"):
        show("Ratio", "3")


def test_linear_controls_are_set_and_read_exactly(live):
    conn, song = live
    song.master_track.devices.append(fake_live.live_device("Limiter"))
    r = conn.send("set_device_parameter", track_index=0, device_index=0, parameter="Input Gain",
                  display_value="12.3 dB", kind="master")
    assert r["display"] == "12 dB" and r["display_number"] == pytest.approx(12.3, abs=0.001)
    ceiling = conn.send("get_device_parameters", track_index=0, device_index=0, kind="master")["parameters"][2]
    assert "display_number" in ceiling  # -24..0 dB in the fake is linear too

    song.master_track.devices.append(fake_live.FakeDevice("EQ", [fake_live.FakeParam("Freq", 0.5, kind="freq")]))
    freq = conn.send("get_device_parameters", track_index=0, device_index=1, kind="master")["parameters"][1]
    assert "display_number" not in freq  # a log sweep isn't linear: it keeps the bisect


@pytest.fixture()
def mcp_call(live, monkeypatch):
    import asyncio
    import json

    import Live
    from livepilot import server

    conn, song = live
    monkeypatch.setattr(server, "live", conn)
    browser = Live.Application.get_application().browser
    monkeypatch.setattr(browser, "load_item",
                        lambda item: song.view.selected_track.devices.append(fake_live.live_device(item.name)))

    def call(tool, args):
        result = asyncio.run(server.mcp.call_tool(tool, args))
        assert len(result.content) == 1
        return json.loads(result.content[0].text)

    return call, song


def _tone(path, amplitude, seconds=6, sr=44100):
    import numpy as np
    import soundfile as sf
    t = np.arange(seconds * sr) / sr
    sf.write(path, amplitude * np.sin(2 * np.pi * 997 * t), sr)
    return path


def test_master_chain_then_match_loudness(mcp_call, tmp_path):
    call, song = mcp_call
    chain = call("build_master_chain", {"target": "streaming"})
    assert chain["chain"] == ["Glue Compressor", "Limiter"] and "failed" not in chain
    glue, limiter = song.master_track.devices
    assert [p.str_for_value(p.value) for p in glue.parameters[1:4]] == ["2", "10", "A"]
    assert limiter.parameters[2].str_for_value(limiter.parameters[2].value) == "-1.0 dB"
    assert limiter.parameters[3].str_for_value(limiter.parameters[3].value) == "True Peak"
    assert call("build_master_chain", {})["added"] == []  # nothing added twice

    # A 997 Hz sine at -20 dBFS peak reads -23 LUFS (EBU test signal), 9 LU under streaming.
    mix = _tone(str(tmp_path / "mix.wav"), 10 ** (-20 / 20))
    r = call("match_loudness", {"mix_path": mix})
    assert abs(r["measured_lufs"] + 23.0) < 0.2 and abs(r["change_db"] - 9.0) < 0.2
    gain_db = lambda: -24.0 + 48.0 * limiter.parameters[1].value
    assert abs(gain_db() - r["change_db"]) < 0.01 and "warning" in r

    # Above 10 dB the Limiter shows whole dB; the next round must add to the exact gain, not "9 dB".
    quieter = _tone(str(tmp_path / "quieter.wav"), 10 ** (-15.3 / 20))
    r2 = call("match_loudness", {"mix_path": quieter})
    assert abs(gain_db() - (r["change_db"] + r2["change_db"])) < 0.01

    on_target = _tone(str(tmp_path / "loud.wav"), 10 ** (-11 / 20))
    assert call("match_loudness", {"mix_path": on_target})["status"].startswith("on target")


def test_arrangement_clips_can_be_copied_along_the_track(mcp_call):
    call, song = mcp_call
    track = song.tracks[0]
    track.clip_slots[0].create_clip(32)
    track.clip_slots[0].clip.name = "Drop"
    assert call("place_clip_in_arrangement", {"track_index": 0, "slot_index": 0, "time": 64})["end"] == 96
    # A bounced track has no Session clips: extend it from its own Arrangement clips.
    r = call("place_clip_in_arrangement", {"track_index": 0, "arrangement_clip_index": 0, "time": 160, "repeats": 2})
    assert (r["start"], r["end"]) == (160, 224)
    # Copies that land before the source still copy the source, not the clip that moved.
    call("place_clip_in_arrangement", {"track_index": 0, "arrangement_clip_index": 2, "time": 0, "repeats": 2})
    starts = sorted(c.start_time for c in track.arrangement_clips)
    assert starts == [0, 32, 64, 160, 192]
    assert {c.name for c in track.arrangement_clips} == {"Drop"}


def test_master_chain_works_with_live_11s_limiter(mcp_call, tmp_path):
    call, song = mcp_call
    song.master_track.devices[:] = [fake_live.live_device("Limiter", legacy=True)]
    assert "failed" not in call("build_master_chain", {"glue": False})
    r = call("match_loudness", {"mix_path": _tone(str(tmp_path / "mix.wav"), 10 ** (-20 / 20))})
    assert "error" not in r and r["limiter_gain"].startswith("Gain = ")
    assert song.master_track.devices[0].parameters[1].value == pytest.approx(9.0, abs=0.2)


def test_match_loudness_uses_a_utility_before_a_plugin(mcp_call, tmp_path):
    call, song = mcp_call
    song.master_track.devices[:] = [fake_live.FakeDevice("Ozone 11", class_name="PluginDevice")]
    assert "error" in call("build_master_chain", {})
    r = call("match_loudness", {"mix_path": _tone(str(tmp_path / "mix.wav"), 10 ** (-17 / 20))})
    assert [d.name for d in song.master_track.devices] == ["Utility", "Ozone 11"]
    assert song.master_track.devices[0].parameters[1].value == pytest.approx(6.0, abs=0.2)  # -20 LUFS -> -14
    assert "Ozone 11" in r["note"]


def test_gain_stage_sets_faders_to_the_target(mcp_call, tmp_path):
    call, song = mcp_call

    class AudioClip(fake_live.FakeClip):
        is_midi_clip, is_audio_clip = False, True
        gain_display_string, pitch_coarse, pitch_fine, warping, warp_mode, warp_markers = "-3.0 dB", 0, 0.0, False, 0, []

    vox = fake_live.FakeTrack("Vox")
    vox.has_midi_input, vox.has_audio_input = False, True
    clip = AudioClip(16, 0.0)
    clip.name, clip.file_path = "Lead", _tone(str(tmp_path / "vox.wav"), 10 ** (-20 / 20))
    vox.arrangement_clips = [clip]
    song.tracks.append(vox)

    # Source -23 LUFS plus -3 dB clip gain = -26; with a +2 offset the target is -16: fader +10,
    # beyond the fader's +6.
    r = call("gain_stage", {"target_lufs": -18.0, "track_offsets": {"vox": 2.0}})
    t = r["tracks"][0]
    assert t["source_lufs"] == pytest.approx(-26.0, abs=0.2) and t["fader_db"] == 6.0 and "note" in t
    assert r["applied"] is False and song.tracks[1].mixer_device.volume.value == 0.85
    r = call("gain_stage", {"target_lufs": -30.0, "apply": True})
    assert r["tracks"][0]["fader_set"] == "-4.0 dB"


def test_record_automation_writes_a_sweep_and_restores_the_set(mcp_call):
    call, song = mcp_call
    song.beats_per_tick = 0.5
    track = song.tracks[0]
    track.arm = True
    song.loop = True
    song.current_song_time = 40.0
    song.tick()
    cutoff = fake_live.RecordingParam(song, "Frequency", 0.0, kind="freq")
    track.devices.append(fake_live.FakeDevice("Auto Filter", [cutoff]))
    volume = fake_live.RecordingParam(song, "Track Volume", 0.85)
    track.mixer_device.volume = volume

    r = call("record_automation", {"lanes": [
        {"track_index": 0, "device_index": 0, "parameter": "Frequency",
         "points": [{"beat": 8, "display": "200 Hz"}, {"beat": 16, "display": "2.00 kHz"}]},
        {"track_index": 0, "parameter": "volume", "points": [{"beat": 12, "display": "0 dB"},
                                                             {"beat": 16, "display": "-12 dB"}]}]})
    assert r["state"] == "done" and r["start_beat"] == 4.0

    beats = [b for b, _ in cutoff.recorded]
    assert beats[0] == 8.0 and beats[-1] == 16.0
    shown = [cutoff.str_for_value(v) for _, v in cutoff.recorded]
    assert shown[0] == "200 Hz" and shown[-1] == "2.00 kHz"
    mid = dict(cutoff.recorded)[12.0]  # halfway along the line in raw value
    assert mid == pytest.approx((cutoff.recorded[0][1] + cutoff.recorded[-1][1]) / 2)
    assert cutoff.gestures == ["begin", "end"]
    assert volume.recorded[0][0] == 12.0 and volume.str_for_value(volume.recorded[-1][1]) == "-12.0 dB"

    # The set is as it was: stopped, not recording, re-armed, looping, playhead back.
    assert not song.is_playing and not song.record_mode and not song.session_automation_record
    assert track.arm and song.loop
    song.tick()
    assert song.current_song_time == 40.0


def test_record_automation_holds_a_value_against_old_automation(mcp_call):
    call, song = mcp_call
    song.beats_per_tick = 0.5
    volume = fake_live.RecordingParam(song, "Track Volume", 0.85)
    song.master_track.mixer_device.volume = volume
    # An old fade from 0 dB at beat 10 down to the bottom at beat 14, then held there.
    song.automation.append((volume, lambda beat: 0.85 * min(1.0, max(0.0, (14 - beat) / 4))))

    r = call("record_automation", {"lanes": [{"kind": "master", "parameter": "volume", "points": [
        {"beat": 8, "display": "0 dB"}, {"beat": 20, "display": "0 dB"}]}]})
    assert r["state"] == "done"
    # Live writes only changes, so the held 0 dB keeps being written, within a hair, to the end.
    held = volume.recorded[0][1]  # what "0 dB" came to at the first point
    written = [b for b, v in volume.recorded if abs(v - held) < 1e-3]
    assert max(b for b, _ in volume.recorded) >= 19.5
    assert all(any(abs(w - b) <= 0.5 for w in written) for b in (9.0, 11.0, 13.0, 15.0, 18.0))
    assert volume.recorded[-1][1] == held


def test_record_automation_refuses_while_session_clips_play(live):
    conn, song = live
    song.tracks[0].playing_slot_index = 0
    with pytest.raises(LiveError, match="Session clips are playing"):
        conn.send("record_automation", lanes=[{"parameter": "volume", "points": [{"beat": 0, "value": 0.5}]}])


def test_warp_to_grid_puts_every_stems_bars_on_the_grid(mcp_call, tmp_path):
    from test_analysis import drifting_stems

    call, song = mcp_call
    (drums, chords), truth = drifting_stems(tmp_path)
    for name, path in (("Drums", drums), ("Chords", chords)):
        track = fake_live.FakeTrack(name)
        track.has_midi_input, track.has_audio_input = False, True
        clip = WarpableClip(40.0, ((0.0, 0.0), (88.0, 40.0)))
        clip.name, clip.file_path = name, path
        track.arrangement_clips = [clip]
        song.tracks.append(track)

    r = call("warp_to_grid", {})
    assert r["applied"] is False and r["beats_tracked_on"] == ["Drums"]
    assert r["bar_1_at_sec"] == pytest.approx(truth[1], abs=0.008)
    assert [m.beat_time for m in song.tracks[1].arrangement_clips[0].real_markers] == [0.0, 88.0]

    r = call("warp_to_grid", {"apply": True})
    assert [(c["track"], c["warp_mode"], c["matches"]) for c in r["clips"]] == [
        ("Drums", "beats", True), ("Chords", "complex_pro", True)]
    for track in song.tracks[1:]:
        markers = sorted((m.beat_time, m.sample_time) for m in track.arrangement_clips[0].real_markers)
        # A marker on each bar's downbeat: beat 4n is the music's downbeat n + 1. (Past the music
        # the tracker carries on in time with it.)
        bars = [(b, s) for b, s in markers if b == int(b) and 1 + int(b) < len(truth)]
        assert len(bars) == (len(truth) - 2) // 4 + 1
        for beat, seconds in bars:
            assert int(beat) % 4 == 0 and seconds == pytest.approx(truth[1 + int(beat)], abs=0.008)
        # The tail marker stops 1 ms short of the file's last sample, which Live refuses.
        assert markers[-1][1] == pytest.approx(40.0 - 0.001)
