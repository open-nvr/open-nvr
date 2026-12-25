# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DETECT_PROFILE: one setting selects a measured model and all its settings."""
import logging

import pytest

from detect_pipeline.profiles import (
    CATALOGUE,
    PROFILE_NAMES,
    PROFILES,
    apply_profile,
    hardware_of,
    resolve,
)
from detect_pipeline.run import config_from_env

import os

REPO_MODELS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")
QC = {"OPENNVR_ACCEL_FLAVOUR": "qualcomm"}
everything = lambda _p: True       # noqa: E731
nothing = lambda _p: False         # noqa: E731


def test_no_profile_changes_nothing():
    env = {"DETECT_PROFILE": "manual", "DETECT_DETECTOR": "onnx", "DETECT_CONF": "0.4",
           "DETECT_ONNX_INPUT": "640"}
    assert apply_profile(env) == env
    assert resolve(env) is None


def test_apply_returns_a_copy_and_leaves_the_input_alone():
    env = dict(QC, DETECT_PROFILE="fast")
    before = dict(env)
    out = apply_profile(env, everything)
    assert env == before and out is not env


def test_every_profile_of_every_hardware_names_catalogue_entries():
    for hardware, rows in PROFILES.items():
        assert set(rows) == set(PROFILE_NAMES), hardware
        for ids in rows.values():
            assert ids and all(i in CATALOGUE for i in ids)
        assert rows["classic"] == ("yolo26n",)


def test_unknown_hardware_is_treated_as_cpu():
    assert hardware_of({}) == "cpu"
    assert hardware_of({"OPENNVR_ACCEL_FLAVOUR": "intel"}) == "cpu"
    assert hardware_of({"OPENNVR_ACCEL_FLAVOUR": " Qualcomm "}) == "qualcomm"


def test_accurate_on_qualcomm_sets_the_whole_detector():
    out = apply_profile(dict(QC, DETECT_PROFILE="accurate", DETECT_DETECTOR="onnx",
                             DETECT_ONNX_BACKEND="auto"), everything)
    assert out["DETECT_DETECTOR"] == "yolox"
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/yolox-m-qcs8275/w8a8/model.onnx"
    assert out["DETECT_ONNX_INPUT"] == "640"
    assert out["DETECT_CONF"] == "0.6"
    assert out["DETECT_ONNX_BACKEND"] == "ort"
    assert out["DETECT_ONNX_PROVIDERS"] == "QNNExecutionProvider:htp"
    assert out["DETECT_MODEL_ID"] == "yolox-m-qcs8275-w8a8"


def test_fast_differs_by_hardware():
    assert apply_profile(dict(QC, DETECT_PROFILE="fast"), everything)["DETECT_ONNX_MODEL"].endswith(
        "yolox-s-qcs8275/w8a8/model.onnx")
    cpu = apply_profile({"DETECT_PROFILE": "fast"}, everything)
    assert cpu["DETECT_ONNX_MODEL"].endswith("yolox_tiny.onnx")
    assert cpu["DETECT_ONNX_INPUT"] == "416" and cpu["DETECT_CONF"] == "0.5"
    # a CPU entry leaves the backend and providers as the operator set them
    assert "DETECT_ONNX_BACKEND" not in cpu and "DETECT_ONNX_PROVIDERS" not in cpu


def test_classic_is_yolo26n_at_its_own_floor():
    out = apply_profile(dict(QC, DETECT_PROFILE="classic"), everything)
    assert out["DETECT_DETECTOR"] == "onnx"
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/yolo26n.onnx"
    assert out["DETECT_CONF"] == "0.4"


def test_auto_takes_the_best_model_that_is_installed(caplog):
    only_s = lambda p: "yolox-s-qcs8275" in p or p.endswith("yolo26n.onnx")   # noqa: E731
    with caplog.at_level(logging.INFO, logger="detect_pipeline.profiles"):
        entry = resolve(dict(QC, DETECT_PROFILE="auto"), only_s)
    assert entry.id == "yolox-s-qcs8275-w8a8"
    assert "YOLOX-m" in caplog.text and "not installed" in caplog.text
    assert resolve(dict(QC, DETECT_PROFILE="auto"), everything).id == "yolox-m-qcs8275-w8a8"
    assert resolve(dict(QC, DETECT_PROFILE="auto"), nothing).id == "yolo26n"


def test_a_named_profile_is_not_swapped_for_another_when_its_file_is_missing():
    assert resolve(dict(QC, DETECT_PROFILE="accurate"), nothing).id == "yolox-m-qcs8275-w8a8"


def test_a_typo_is_ignored_and_said(caplog):
    env = {"DETECT_PROFILE": "acurate", "DETECT_DETECTOR": "onnx"}
    with caplog.at_level(logging.ERROR, logger="detect_pipeline.profiles"):
        assert apply_profile(env) == env
    assert "acurate" in caplog.text


def test_a_leftover_conf_is_replaced_and_named(caplog):
    with caplog.at_level(logging.WARNING, logger="detect_pipeline.profiles"):
        out = apply_profile(dict(QC, DETECT_PROFILE="accurate", DETECT_CONF="0.4"), everything)
    assert out["DETECT_CONF"] == "0.6"
    assert "DETECT_CONF=0.4 is ignored" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="detect_pipeline.profiles"):
        apply_profile(dict(QC, DETECT_PROFILE="accurate", DETECT_CONF="0.6"), everything)
    assert "ignored" not in caplog.text


def test_weights_dir_and_an_explicit_model_id_are_respected():
    out = apply_profile(dict(QC, DETECT_PROFILE="fast", DETECT_WEIGHTS_DIR="/w", DETECT_MODEL_ID="mine"), everything)
    assert out["DETECT_ONNX_MODEL"] == "/w/yolox-s-qcs8275/w8a8/model.onnx"
    assert out["DETECT_MODEL_ID"] == "mine"


@pytest.mark.parametrize("profile,detector,conf,model_id", [
    ("accurate", "yolox", 0.6, "yolox-m-qcs8275-w8a8"),
    ("classic", "onnx", 0.4, "yolo26n"),
])
def test_the_service_config_follows_the_profile(profile, detector, conf, model_id):
    cfg = config_from_env(dict(QC, DETECT_PROFILE=profile, DETECT_DETECTOR="onnx", DETECT_CONF="0.4",
                               DETECT_ONNX_MODEL="/app/model_weights/yolo26n.onnx"))
    assert cfg.detector == detector
    assert cfg.detect_conf == pytest.approx(conf)
    assert cfg.model_id == model_id
    assert cfg.onnx_input == 640


def test_a_model_is_found_in_the_repository_mount_when_the_volume_lacks_it():
    in_repo = lambda p: p.startswith("/app/models/")          # noqa: E731
    out = apply_profile(dict(QC, DETECT_PROFILE="auto"), in_repo)
    assert out["DETECT_ONNX_MODEL"] == "/app/models/yolox-m-qcs8275/w8a8/model.onnx"


def test_the_weights_volume_wins_over_the_repository_mount():
    out = apply_profile(dict(QC, DETECT_PROFILE="accurate"), everything)
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/yolox-m-qcs8275/w8a8/model.onnx"


def test_a_missing_model_is_named_at_its_place_in_the_weights_volume():
    out = apply_profile(dict(QC, DETECT_PROFILE="accurate", DETECT_MODELS_DIR="/elsewhere"), nothing)
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/yolox-m-qcs8275/w8a8/model.onnx"


def test_the_catalogue_files_for_qualcomm_exist_in_the_repository():
    """The overlay mounts detect-pipeline/models at /app/models; a catalogue
    entry that names a file the repository does not have would make
    ``accurate`` fail on every fresh install."""
    import pathlib

    models = pathlib.Path(__file__).resolve().parents[1] / "models"
    for profile in ("accurate", "fast"):
        for entry_id in PROFILES["qualcomm"][profile]:
            entry = CATALOGUE[entry_id]
            assert (models / entry.file).is_file(), entry.file
            assert (models / entry.file).with_name("model.bin").is_file(), entry.file


def test_auto_skips_a_build_compiled_for_another_chip(caplog):
    env = dict(QC, DETECT_PROFILE="auto")
    with caplog.at_level(logging.INFO):
        assert resolve(env, everything, soc="QCS6490").id == "yolo26n"
    assert "compiled for QCS8275" in caplog.text
    assert resolve(env, everything, soc="qcs8275").id == "yolox-m-qcs8275-w8a8"
    # A chip the kernel does not name rules nothing out.
    assert resolve(env, everything, soc="").id == "yolox-m-qcs8275-w8a8"


def test_a_named_profile_on_the_wrong_chip_is_kept_and_reported(caplog):
    env = dict(QC, DETECT_PROFILE="accurate")
    with caplog.at_level(logging.ERROR):
        out = apply_profile(env, everything, soc="QCS6490")
    assert out["DETECT_MODEL_ID"] == "yolox-m-qcs8275-w8a8"
    assert "DETECTION WILL BE OFF" in caplog.text and "QCS6490" in caplog.text


def test_a_named_profile_with_no_file_says_detection_will_be_off(caplog):
    with caplog.at_level(logging.ERROR):
        out = apply_profile({"DETECT_PROFILE": "fast"}, nothing, soc="")
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/yolox_tiny.onnx"
    assert "yolox_tiny.onnx" in caplog.text and "DETECTION WILL BE OFF" in caplog.text


def test_read_soc_reads_the_kernel_name_and_tolerates_its_absence(tmp_path):
    from detect_pipeline.profiles import read_soc

    f = tmp_path / "machine"
    f.write_text("qcs8275\n")
    assert read_soc(str(f)) == "QCS8275"
    assert read_soc(str(tmp_path / "none")) == ""


# ── auto by camera count, the hardware default, the crossing notice ──

M, S = "yolox-m-qcs8275-w8a8", "yolox-s-qcs8275-w8a8"
AUTO = dict(QC, DETECT_PROFILE="auto")


@pytest.mark.parametrize("cameras, want", [
    (None, M), (0, M), (1, M), (12, M), (13, S), (20, S),
    (21, S),            # past everything measured: the one that holds the most
])
def test_auto_picks_by_the_number_of_cameras(cameras, want):
    assert resolve(AUTO, everything, soc="QCS8275", cameras=cameras).id == want


def test_auto_past_the_measured_range_never_falls_to_an_unmeasured_model(caplog):
    with caplog.at_level(logging.WARNING):
        out = apply_profile(AUTO, everything, soc="QCS8275", cameras=40)
    assert out["DETECT_MODEL_ID"] == S
    assert "measured to hold 20" in caplog.text


def test_auto_with_only_the_larger_model_installed_keeps_it_for_many_cameras():
    only_m = lambda p: "yolox-m" in p or "yolo26n" in p      # noqa: E731
    assert resolve(AUTO, only_m, soc="QCS8275", cameras=18).id == M


def test_the_count_does_not_move_a_named_profile():
    env = dict(QC, DETECT_PROFILE="accurate")
    assert resolve(env, everything, soc="QCS8275", cameras=50).id == M


def test_a_qualcomm_image_defaults_to_auto(caplog):
    from detect_pipeline.profiles import selected_profile, wants_camera_count

    assert selected_profile(QC) == ("auto", True)
    assert wants_camera_count(QC)
    with caplog.at_level(logging.INFO):
        out = apply_profile(dict(QC, DETECT_CONF="0.4"), everything, soc="QCS8275", cameras=3)
    assert out["DETECT_MODEL_ID"] == M and out["DETECT_CONF"] == "0.6"
    assert "DETECT_PROFILE=manual" in caplog.text


def test_the_intel_image_has_no_default_profile():
    """YOLOX-tiny has not been run through OpenVINO: nothing changes there
    until someone asks for a profile."""
    from detect_pipeline.profiles import selected_profile

    intel = {"OPENNVR_ACCEL_FLAVOUR": "intel", "DETECT_CONF": "0.35"}
    assert selected_profile(intel) == ("", False)
    assert apply_profile(intel, everything) == intel


TINY_SHA = dict(CATALOGUE["yolox-tiny"].checksums)["yolox_tiny.onnx"]


def test_the_cpu_image_runs_yolox_tiny_by_default(caplog):
    from detect_pipeline.profiles import selected_profile

    assert selected_profile({}) == ("auto", True)
    with caplog.at_level(logging.INFO):
        out = apply_profile({"DETECT_CONF": "0.4"}, everything, soc="", digest=lambda _p: TINY_SHA)
    # the 0.4 every .env starts with is replaced and said, but is no warning
    said = [r for r in caplog.records if "DETECT_CONF=0.4 is ignored" in r.getMessage()]
    assert [r.levelno for r in said] == [logging.INFO]
    assert out["DETECT_DETECTOR"] == "yolox"
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/yolox_tiny.onnx"
    assert (out["DETECT_ONNX_INPUT"], out["DETECT_CONF"]) == ("416", "0.5")
    assert out["DETECT_MODEL_ID"] == "yolox-tiny"
    # the copy the image carries is found when the weights volume has none
    in_image = lambda p: p == "/app/models/yolox_tiny.onnx" or p.endswith("yolo26n.onnx")   # noqa: E731
    out = apply_profile({}, in_image, soc="", digest=lambda _p: TINY_SHA)
    assert out["DETECT_ONNX_MODEL"] == "/app/models/yolox_tiny.onnx"


@pytest.mark.parametrize("digest", [None, lambda _p: "0" * 64])
def test_the_cpu_default_keeps_yolo26n_when_yolox_tiny_is_missing_or_changed(digest, caplog):
    """An older image, a source install, a replaced file: the install keeps
    the model it has, with every hand setting, and the log says why."""
    env = {"DETECT_CONF": "0.35"}
    exists = (lambda p: p.endswith("yolo26n.onnx")) if digest is None else everything
    with caplog.at_level(logging.INFO):
        assert apply_profile(env, exists, soc="", digest=digest) == env
    assert "YOLOX-tiny" in caplog.text and "trying the next" in caplog.text


@pytest.mark.parametrize("hand", [
    {"DETECT_DETECTOR": "rfdetr"},
    {"DETECT_ONNX_MODEL": "/app/model_weights/custom.onnx"},
    {"DETECT_PROFILE": "classic"},
])
def test_the_cpu_default_steps_aside_for_a_detector_chosen_by_hand(hand):
    out = apply_profile(dict(hand), everything, soc="", digest=lambda _p: TINY_SHA)
    assert out.get("DETECT_DETECTOR") != "yolox"


@pytest.mark.parametrize("word", ["manual", "off", "none", "MANUAL"])
def test_manual_keeps_the_hand_settings_on_a_qualcomm_image(word):
    env = dict(QC, DETECT_PROFILE=word, DETECT_CONF="0.35")
    assert apply_profile(env, everything, soc="QCS8275") == env


@pytest.mark.parametrize("hand", [
    {"DETECT_DETECTOR": "yolox"},
    {"DETECT_DETECTOR": "rfdetr"},
    {"DETECT_ONNX_MODEL": "/app/model_weights/my_model.onnx"},
    {"DETECT_ONNX_PROVIDERS": "QNNExecutionProvider:cpu"},
    {"DETECT_ONNX_BACKEND": "cvdnn"},
    {"DETECT_ONNX_INPUT": "960"},
])
def test_the_default_steps_aside_for_a_detector_chosen_by_hand(hand):
    env = dict(QC, **hand)
    assert apply_profile(env, everything, soc="QCS8275") == env


def test_the_default_changes_nothing_when_only_the_stock_model_is_usable():
    # Another Qualcomm chip, or an install without the models folder: the
    # tuned DETECT_CONF of a YOLO26n install must survive the upgrade.
    env = dict(QC, DETECT_CONF="0.35", DETECT_ONNX_MODEL="/app/model_weights/yolo26n.onnx")
    assert apply_profile(env, everything, soc="QCS6490") == env
    assert apply_profile(env, nothing, soc="QCS8275") == env


def test_the_advisor_speaks_once_per_crossing_and_never_for_a_fit(caplog):
    from detect_pipeline.profiles import FleetAdvisor

    adv = FleetAdvisor(AUTO, CATALOGUE[M], everything, soc="QCS8275")
    with caplog.at_level(logging.WARNING):
        adv(5); adv(12)                      # noqa: E702
        assert caplog.text == ""
        adv(14)
        assert "auto would run YOLOX-s" in caplog.text and "Restart" in caplog.text
        caplog.clear()
        adv(15); adv(16)                     # noqa: E702
        assert caplog.text == ""
        adv(8)                               # back under the line: no warning
        assert caplog.text == ""
        adv(13)
        assert "auto would run YOLOX-s" in caplog.text


def test_the_advisor_is_silent_without_a_running_entry_or_cameras():
    from detect_pipeline.profiles import FleetAdvisor

    FleetAdvisor(AUTO, None, everything, soc="QCS8275")(30)
    FleetAdvisor(AUTO, CATALOGUE[M], everything, soc="QCS8275")(0)


def test_counting_cameras_retries_and_gives_up_as_unknown():
    from types import SimpleNamespace as NS

    from detect_pipeline.run import count_analysed_cameras

    answers = iter([None, [NS(analyze=True), NS(analyze=False), NS(analyze=True)]])
    slept = []
    provider = NS(list_cameras=lambda: next(answers))
    assert count_analysed_cameras(provider, sleep=slept.append) == 2
    assert slept == [5.0]

    def boom():
        raise OSError("core is down")

    assert count_analysed_cameras(NS(list_cameras=boom), tries=3, sleep=slept.append) is None


def test_config_from_env_takes_the_camera_count(tmp_path):
    # The real files of the repository, so the checksums are checked too.
    env = dict(AUTO, DETECT_MODELS_DIR=REPO_MODELS, DETECT_WEIGHTS_DIR=str(tmp_path / "none"))
    assert config_from_env(env, cameras=4).model_id == M
    assert config_from_env(env, cameras=16).model_id == S


def test_what_the_qualcomm_overlay_passes_is_still_stock():
    env = dict(QC, DETECT_DETECTOR="onnx", DETECT_ONNX_MODEL="/app/model_weights/yolo26n.onnx",
               DETECT_ONNX_INPUT="640", DETECT_ONNX_BACKEND="ort",
               DETECT_ONNX_PROVIDERS="QNNExecutionProvider:htp", DETECT_PROFILE="")
    assert apply_profile(env, everything, soc="QCS8275", cameras=2)["DETECT_MODEL_ID"] == M


def test_a_mistyped_profile_is_reported_once(caplog):
    env = dict(QC, DETECT_PROFILE="acurate")
    with caplog.at_level(logging.ERROR):
        from detect_pipeline.profiles import wants_camera_count
        assert not wants_camera_count(env) and resolve(env) is None
        assert apply_profile(env) == env
    assert caplog.text.count("is not one of") == 1


# ── checksums and measured numbers ──────────────────────────────────

def _copy_models(tmp_path):
    import shutil

    dst = tmp_path / "models"
    shutil.copytree(REPO_MODELS, dst)
    return dst


# Compiled builds the catalogue knows but the repository does not carry: the
# 8-bit aerial and seabed models are not published yet (models/README.md has
# the recipe), so their profiles run the float build wherever they are not
# installed.
COMPILED_NOT_IN_REPO = {"aerial-yolox-s-qcs8275-w8a8", "seabed-yolox-s-qcs8275-w8a8"}


def test_the_catalogue_checksums_are_those_of_the_files_in_the_repository():
    from detect_pipeline.profiles import integrity, sha256_file

    checked = 0
    for e in CATALOGUE.values():
        # Only the compiled builds are kept in the repository. A model that
        # is downloaded (YOLOX-tiny) has a checksum and no file here.
        if not e.checksums or not e.soc or e.id in COMPILED_NOT_IN_REPO:
            assert all(len(h) == 64 and set(h) <= set("0123456789abcdef") for _, h in e.checksums)
            continue
        path = os.path.join(REPO_MODELS, e.file)
        assert integrity(e, path) is None, e.id
        # and they agree with the SHA256SUMS file kept beside the models
        folder = os.path.dirname(os.path.dirname(path))
        with open(os.path.join(folder, "SHA256SUMS")) as f:
            sums = dict(reversed(line.split()) for line in f)
        variant = os.path.basename(os.path.dirname(path))
        for name, want in e.checksums:
            assert sums[f"{variant}/{name}"] == want == sha256_file(os.path.join(os.path.dirname(path), name))
            checked += 1
    assert checked >= 4


def test_every_compiled_entry_lists_checksums_and_every_measured_claim_has_numbers():
    for e in CATALOGUE.values():
        if e.soc:
            assert e.checksums, e.id
        # What ``auto`` may pick by camera count needs the count and the
        # label-set score; a model only ever chosen by name does not.
        if e.soc and any(e.id in rows["auto"] for rows in PROFILES.values()):
            assert e.measured and e.max_cameras, e.id
        if e.measured:
            lo, hi = e.measured.ms_per_crop
            assert 0 < lo <= hi and 0 <= e.measured.people_found <= 100


def test_auto_passes_over_a_model_whose_file_was_changed(tmp_path, caplog):
    models = _copy_models(tmp_path)
    with open(models / "yolox-m-qcs8275" / "w8a8" / "model.bin", "ab") as f:
        f.write(b"x")
    env = dict(AUTO, DETECT_MODELS_DIR=str(models), DETECT_WEIGHTS_DIR=str(tmp_path / "none"))
    with caplog.at_level(logging.INFO):
        assert resolve(env, soc="QCS8275", cameras=3).id == S
    assert "not the build this version was measured with" in caplog.text


def test_auto_passes_over_a_model_with_a_file_missing(tmp_path):
    models = _copy_models(tmp_path)
    os.remove(models / "yolox-m-qcs8275" / "w8a8" / "model.bin")
    env = dict(AUTO, DETECT_MODELS_DIR=str(models), DETECT_WEIGHTS_DIR=str(tmp_path / "none"))
    assert resolve(env, soc="QCS8275", cameras=3).id == S


def test_a_named_profile_with_a_changed_file_is_kept_and_reported(tmp_path, caplog):
    models = _copy_models(tmp_path)
    with open(models / "yolox-m-qcs8275" / "w8a8" / "model.bin", "ab") as f:
        f.write(b"x")
    env = dict(QC, DETECT_PROFILE="accurate", DETECT_MODELS_DIR=str(models),
               DETECT_WEIGHTS_DIR=str(tmp_path / "none"))
    with caplog.at_level(logging.ERROR):
        out = apply_profile(env, soc="QCS8275")
    assert out["DETECT_MODEL_ID"] == M
    assert "not the build" in caplog.text and "DETECT_PROFILE=manual" in caplog.text


def test_the_digest_is_remembered_until_the_file_changes(tmp_path):
    from detect_pipeline import profiles

    f = tmp_path / "m.bin"
    f.write_bytes(b"abc")
    first = profiles.sha256_file(str(f))
    assert first == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert profiles.sha256_file(str(f)) == first
    f.write_bytes(b"abcd")
    assert profiles.sha256_file(str(f)) != first


def test_describe_is_what_a_settings_page_needs(tmp_path):
    import json

    from detect_pipeline.profiles import describe

    env = dict(QC, DETECT_MODELS_DIR=REPO_MODELS, DETECT_WEIGHTS_DIR=str(tmp_path / "none"))
    d = describe(env, soc="QCS8275", cameras=14)
    json.dumps(d)                                   # plain data
    assert (d["hardware"], d["profile"], d["implicit"], d["selected"]) == ("qualcomm", "auto", True, S)
    by_id = {e["id"]: e for e in d["entries"]}
    assert by_id[M]["installed"] and by_id[M]["verified"] is True
    assert by_id[M]["measured"]["people_found_pct"] == 72 and by_id[M]["max_cameras"] == 12
    assert by_id["yolo26n"]["installed"] is False and by_id["yolo26n"]["verified"] is None
    assert d["profiles"]["fast"] == [S]
    assert d["would_run"] == {"auto": S, "accurate": M, "fast": S, "classic": "yolo26n",
                              "aerial": "aerial-26n", "aerial-yolox": "aerial-yolox-s",
                              "seabed": "seabed-yolox-s", "pool": "pool-yolox-s",
                              "pool-underwater": "pool-underwater-yolox-s",
                              "pool-distress": "pool-distress-yolox-s"}
    other = describe(env, soc="QCS6490")
    assert "compiled for QCS8275" in {e["id"]: e for e in other["entries"]}[M]["problem"]
    cpu = describe({"DETECT_WEIGHTS_DIR": str(tmp_path / "none")}, soc="")
    # the CPU default with no YOLOX-tiny installed ends at the stock model
    assert (cpu["profile"], cpu["implicit"], cpu["selected"]) == ("auto", True, "yolo26n")
    assert cpu["would_run"]["accurate"] == cpu["would_run"]["fast"] == "yolox-tiny"
    assert [e["id"] for e in cpu["entries"]] == ["yolox-tiny", "yolo26n", "aerial-26n",
                                                 "aerial-yolox-s", "seabed-yolox-s",
                                                 "pool-yolox-s", "pool-underwater-yolox-s",
                                                 "pool-distress-yolox-s"]


def test_a_changed_copy_in_the_weights_volume_does_not_hide_the_good_one(tmp_path, caplog):
    import shutil

    volume = tmp_path / "volume"
    shutil.copytree(os.path.join(REPO_MODELS, "yolox-m-qcs8275"), volume / "yolox-m-qcs8275")
    with open(volume / "yolox-m-qcs8275" / "w8a8" / "model.bin", "ab") as f:
        f.write(b"x")
    env = dict(DETECT_MODELS_DIR=REPO_MODELS, DETECT_WEIGHTS_DIR=str(volume), **QC)
    for profile in ("auto", "accurate"):
        with caplog.at_level(logging.ERROR):
            out = apply_profile(dict(env, DETECT_PROFILE=profile), soc="QCS8275", cameras=2)
        assert out["DETECT_ONNX_MODEL"] == os.path.join(REPO_MODELS, "yolox-m-qcs8275/w8a8/model.onnx")
    assert caplog.text == ""
    # and a good copy in the volume is still the one used
    good = tmp_path / "good"
    shutil.copytree(os.path.join(REPO_MODELS, "yolox-m-qcs8275"), good / "yolox-m-qcs8275")
    out = apply_profile(dict(env, DETECT_PROFILE="accurate", DETECT_WEIGHTS_DIR=str(good)), soc="QCS8275")
    assert out["DETECT_ONNX_MODEL"].startswith(str(good))


def test_describing_and_advising_write_no_log_lines(tmp_path, caplog):
    from detect_pipeline.profiles import FleetAdvisor, describe

    env = dict(AUTO, DETECT_MODELS_DIR=str(tmp_path / "empty"), DETECT_WEIGHTS_DIR=str(tmp_path / "none"))
    with caplog.at_level(logging.INFO):
        describe(env, soc="QCS8275", cameras=3)
        FleetAdvisor(env, CATALOGUE["yolo26n"], soc="QCS8275").wanted(3)
    assert caplog.text == ""


# ── the administrator's choice and the status document ──────────────

@pytest.mark.parametrize("conf, want", [
    (None, None), ({}, None), ({"profile": None}, None), ({"profile": ""}, None),
    ({"profile": "Fast"}, "fast"), ({"profile": "manual"}, "manual"),
    ({"profile": "turbo"}, None), ({"gate_mode": "shadow"}, None),
])
def test_the_managed_profile_is_read_from_cores_answer(conf, want):
    from detect_pipeline.profiles import managed_profile

    assert managed_profile(conf) == want


def test_a_changed_choice_is_seen_and_an_older_core_changes_nothing():
    from detect_pipeline.run import profile_changed

    assert not profile_changed(None, "fast")
    assert not profile_changed({"gate_mode": "off"}, "fast")       # core without the field
    assert not profile_changed({"profile": "fast"}, "fast")
    assert not profile_changed({"profile": None}, None)
    assert profile_changed({"profile": "accurate"}, "fast")
    assert profile_changed({"profile": None}, "fast")              # choice cleared
    assert profile_changed({"profile": "fast"}, None)
    assert not profile_changed({"profile": "turbo"}, None)         # unknown = no choice


def test_the_status_document_says_what_runs_and_what_a_restart_would_run(tmp_path):
    import json

    from detect_pipeline.profiles import DetectorStatus

    env = dict(QC, DETECT_MODELS_DIR=REPO_MODELS, DETECT_WEIGHTS_DIR=str(tmp_path / "none"))
    told = []
    st = DetectorStatus(env, cameras=3, managed=None, detector="yolox", model_id=M,
                        advisor=told.append, soc="QCS8275")
    d = st.document()
    json.dumps(d)
    assert (d["running"], d["selected"], d["restart_would_switch"]) == (M, M, False)
    assert (d["profile"], d["implicit"], d["managed"], d["cameras"]) == ("auto", True, None, 3)
    st.on_fleet_size(15)
    d = st.document()
    assert told == [15]
    assert (d["running"], d["selected"], d["restart_would_switch"]) == (M, S, True)
    assert (d["cameras"], d["cameras_at_start"]) == (15, 3)


def test_the_status_document_for_a_managed_choice_and_for_hand_settings(tmp_path):
    from detect_pipeline.profiles import DetectorStatus

    env = dict(QC, DETECT_PROFILE="fast", DETECT_MODELS_DIR=REPO_MODELS,
               DETECT_WEIGHTS_DIR=str(tmp_path / "none"))
    d = DetectorStatus(env, cameras=None, managed="fast", soc="QCS8275").document()
    assert (d["running"], d["profile"], d["implicit"], d["managed"]) == (S, "fast", False, "fast")
    # Hand settings: nothing from the catalogue is "running".
    d = DetectorStatus({"DETECT_PROFILE": "manual", "DETECT_WEIGHTS_DIR": str(tmp_path / "none")},
                       cameras=None, managed=None, detector="onnx", model_id="yolo26n", soc="").document()
    assert (d["running"], d["profile"], d["running_model_id"]) == (None, "manual", "yolo26n")
    # The Qualcomm default that stepped aside (another chip) also runs the hand settings.
    d = DetectorStatus(dict(QC, DETECT_MODELS_DIR=REPO_MODELS, DETECT_WEIGHTS_DIR=str(tmp_path / "none")),
                       cameras=1, managed=None, soc="QCS6490").document()
    assert d["running"] is None


def test_the_choice_is_asked_at_start_with_a_short_retry():
    from detect_pipeline.run import read_managed_profile

    answers = iter([None, {"gate_mode": None, "profile": "fast"}])
    slept = []
    assert read_managed_profile(lambda: next(answers), sleep=slept.append) == "fast"
    assert slept == [2.0]
    assert read_managed_profile(lambda: None, sleep=slept.append) is None      # core never answered
    assert read_managed_profile(lambda: {"gate_mode": "off"}, sleep=slept.append) is None   # older core
    assert len(slept) == 3


def test_the_status_document_says_when_the_model_did_not_load(tmp_path):
    from detect_pipeline.profiles import DetectorStatus

    env = dict(QC, DETECT_PROFILE="accurate", DETECT_MODELS_DIR=REPO_MODELS,
               DETECT_WEIGHTS_DIR=str(tmp_path / "none"))
    st = DetectorStatus(env, cameras=1, managed=None, detector="yolox", model_id=M, soc="QCS8275")
    assert st.document()["detection_off"] is False
    st.loaded = "OnnxYoloxDetector"
    assert st.document()["detection_off"] is False
    st.loaded = "StubDetector"
    d = st.document()
    assert d["detection_off"] is True and d["loaded"] == "StubDetector"


def test_yolox_tiny_carries_its_cpu_numbers_and_is_never_called_faster(tmp_path):
    """Measured 2026-12-17 at its own floor of 0.5: on a CPU it finds what
    YOLO26n finds for about the same time. It is the default there, not a
    quicker model, so nothing may step down to or from it."""
    from detect_pipeline.profiles import faster_entry, integrity

    tiny, stock = CATALOGUE["yolox-tiny"], CATALOGUE["yolo26n"]
    m = tiny.measured
    assert tiny.conf == 0.5 and (m.people_found, m.vehicles_found, m.false_alarms) == (65, 59, 7)
    assert m.timed_on != stock.measured.timed_on      # CPU time, not the NPU's
    env = {"DETECT_WEIGHTS_DIR": str(tmp_path)}
    (tmp_path / "yolox_tiny.onnx").write_bytes(b"not the release file")
    (tmp_path / "yolo26n.onnx").write_bytes(b"x")
    assert "not the build" in integrity(tiny, str(tmp_path / "yolox_tiny.onnx"))
    good = lambda _p: TINY_SHA          # noqa: E731
    assert faster_entry(stock, env, soc="", digest=good) is None
    assert faster_entry(tiny, env, soc="", digest=good) is None


# --- aerial: a model of its own, with its own class names -------------------

@pytest.mark.parametrize("hardware", [{}, QC])
def test_the_aerial_profile_sets_the_whole_detector_and_its_names(hardware):
    out = apply_profile(dict(hardware, DETECT_PROFILE="aerial"), everything)
    assert out["DETECT_DETECTOR"] == "onnx"
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/aerial-26n-1280.onnx"
    assert out["DETECT_ONNX_INPUT"] == "1280"
    assert out["DETECT_CONF"] == "0.35"
    assert out["DETECT_MODEL_ID"] == "aerial-26n"
    names = out["DETECT_ONNX_LABELS"].split(",")
    assert names[:2] == ["person", "car"] and len(names) == 10


def test_a_coco_profile_clears_names_left_by_another_model():
    out = apply_profile({"DETECT_PROFILE": "classic", "DETECT_ONNX_LABELS": "person,car"}, everything)
    assert out["DETECT_ONNX_LABELS"] == ""
    assert config_from_env({"DETECT_PROFILE": "classic",
                            "DETECT_ONNX_LABELS": "person,car"}).onnx_labels == ()


def test_the_service_config_carries_the_aerial_names(tmp_path):
    (tmp_path / "aerial-26n-1280.onnx").write_bytes(b"x")
    cfg = config_from_env({"DETECT_PROFILE": "aerial", "DETECT_WEIGHTS_DIR": str(tmp_path)})
    assert cfg.onnx_input == 1280
    assert cfg.onnx_labels == CATALOGUE["aerial-26n"].labels


def test_auto_never_runs_the_aerial_model():
    for rows in PROFILES.values():
        assert "aerial-26n" not in rows["auto"]
        assert "aerial-yolox-s" not in rows["auto"]
        assert "seabed-yolox-s" not in rows["auto"]
        assert "pool-yolox-s" not in rows["auto"]
        assert "pool-underwater-yolox-s" not in rows["auto"]
        assert "pool-distress-yolox-s" not in rows["auto"]


def test_a_camera_can_choose_the_aerial_model_when_it_is_installed():
    from detect_pipeline.profiles import camera_entry

    entry, problem = camera_entry("aerial", {}, everything, soc="")
    assert problem is None and entry.id == "aerial-26n"
    entry, problem = camera_entry("aerial", {}, nothing, soc="")
    assert entry is None and "not installed" in problem


def test_only_models_of_their_own_carry_names():
    for e in CATALOGUE.values():
        assert bool(e.labels) == e.id.startswith(("aerial-", "seabed-", "pool-")), e.id
        assert len(set(e.labels)) == len(e.labels)



# --- aerial-yolox: the aerial job built on YOLOX ----------------------------

AERIAL8 = "aerial-yolox-s-qcs8275-w8a8"


def _without_the_compiled_aerial_build(path):
    return "aerial-yolox-s-qcs8275" not in path


@pytest.mark.parametrize("hardware,exists", [({}, everything), (QC, _without_the_compiled_aerial_build)])
def test_the_aerial_yolox_profile_sets_the_yolox_family_and_the_same_names(hardware, exists):
    out = apply_profile(dict(hardware, DETECT_PROFILE="aerial-yolox"), exists)
    assert out["DETECT_DETECTOR"] == "yolox"
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/aerial-yolox-s-1280.onnx"
    assert out["DETECT_ONNX_INPUT"] == "1280"
    assert out["DETECT_CONF"] == "0.45"
    assert out["DETECT_MODEL_ID"] == "aerial-yolox-s"
    assert out["DETECT_ONNX_LABELS"].split(",") == list(CATALOGUE["aerial-26n"].labels)


def test_on_the_qualcomm_chip_the_aerial_yolox_profile_runs_the_compiled_build_when_it_is_there():
    out = apply_profile(dict(QC, DETECT_PROFILE="aerial-yolox"), everything, soc="QCS8275")
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/aerial-yolox-s-qcs8275/w8a8/model.onnx"
    assert out["DETECT_MODEL_ID"] == AERIAL8
    assert (out["DETECT_DETECTOR"], out["DETECT_ONNX_INPUT"], out["DETECT_CONF"]) == ("yolox", "1280", "0.45")
    assert (out["DETECT_ONNX_BACKEND"], out["DETECT_ONNX_PROVIDERS"]) == ("ort", "QNNExecutionProvider:htp")
    # the same class names as the float build: one set of camera assignments fits both
    assert out["DETECT_ONNX_LABELS"].split(",") == list(CATALOGUE["aerial-yolox-s"].labels)


def test_the_aerial_yolox_profile_falls_back_to_the_float_build(caplog):
    from detect_pipeline.profiles import camera_entry, resolve

    env = dict(QC, DETECT_PROFILE="aerial-yolox")
    # not installed: every board today, the compiled file is not published
    with caplog.at_level(logging.INFO):
        assert resolve(env, _without_the_compiled_aerial_build, soc="QCS8275").id == "aerial-yolox-s"
    assert "is not installed" in caplog.text and "running YOLOX-s trained on drone footage" in caplog.text
    # another Qualcomm chip: the build compiled for QCS8275 cannot load there
    assert resolve(env, everything, soc="QCS6490").id == "aerial-yolox-s"
    # a file that is not the measured build
    assert resolve(env, everything, soc="QCS8275", digest=lambda p: "0" * 64).id == "aerial-yolox-s"
    # the same three for a camera's own choice
    for exists, soc, digest in ((_without_the_compiled_aerial_build, "QCS8275", None),
                                (everything, "QCS6490", None)):
        entry, problem = camera_entry("aerial-yolox", QC, exists, soc=soc, digest=digest)
        assert problem is None and entry.id == "aerial-yolox-s"
    entry, problem = camera_entry("aerial-yolox", QC, everything, soc="QCS8275")
    assert problem is None and entry.id == AERIAL8
    # nothing installed at all: the problem named is the float file's, the one anybody can fetch
    entry, problem = camera_entry("aerial-yolox", QC, nothing, soc="QCS8275")
    assert entry is None and "not installed" in problem and "qcs8275" not in problem
    assert "aerial-yolox-s-1280.onnx" in problem


def test_a_profile_with_one_build_never_falls_back():
    from detect_pipeline.profiles import camera_entry, resolve

    # `accurate` names one model: missing, it fails on that model, it does not become another
    assert resolve(dict(QC, DETECT_PROFILE="accurate"), nothing, soc="QCS8275").id == M
    entry, problem = camera_entry("accurate", QC, nothing, soc="QCS8275")
    assert entry is None and "not installed" in problem
    for rows in PROFILES.values():
        for name, ids in rows.items():
            if name != "auto" and len(ids) > 1:
                # more than one id is one model in several builds: same names, floor and input
                first = CATALOGUE[ids[0]]
                for i in ids[1:]:
                    e = CATALOGUE[i]
                    assert (e.labels, e.conf, e.input, e.family) == (first.labels, first.conf, first.input, first.family)


def test_both_aerial_yolox_builds_report_the_aerial_yolox_profile():
    from detect_pipeline.profiles import profile_running

    assert profile_running(CATALOGUE[AERIAL8], QC) == "aerial-yolox"
    assert profile_running(CATALOGUE["aerial-yolox-s"], QC) == "aerial-yolox"
    assert profile_running(CATALOGUE["aerial-yolox-s"], {}) == "aerial-yolox"


def test_the_two_aerial_models_agree_on_their_classes():
    # One set of camera assignments (boat, life_saving, ...) must fit both.
    assert CATALOGUE["aerial-yolox-s"].labels == CATALOGUE["aerial-26n"].labels
    assert CATALOGUE["aerial-yolox-s"].licence.startswith("AGPL-3.0-or-later (OpenNVR)")


def test_a_camera_can_choose_the_aerial_yolox_model_when_it_is_installed():
    from detect_pipeline.profiles import camera_entry

    entry, problem = camera_entry("aerial-yolox", {}, everything, soc="")
    assert problem is None and entry.id == "aerial-yolox-s"
    entry, problem = camera_entry("aerial-yolox", {}, nothing, soc="")
    assert entry is None and "not installed" in problem


# --- seabed: the model for an underwater vehicle's camera ------------------

SEABED8 = "seabed-yolox-s-qcs8275-w8a8"


def _without_the_compiled_seabed_build(path):
    return "seabed-yolox-s-qcs8275" not in path


@pytest.mark.parametrize("hardware,exists", [({}, everything), (QC, _without_the_compiled_seabed_build)])
def test_the_seabed_profile_sets_the_yolox_family_and_its_forty_names(hardware, exists):
    out = apply_profile(dict(hardware, DETECT_PROFILE="seabed"), exists)
    assert out["DETECT_DETECTOR"] == "yolox"
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/seabed-yolox-s-1280.onnx"
    assert out["DETECT_ONNX_INPUT"] == "1280"
    assert out["DETECT_CONF"] == "0.4"
    assert out["DETECT_MODEL_ID"] == "seabed-yolox-s"
    names = out["DETECT_ONNX_LABELS"].split(",")
    # The order is the model's: a name out of place puts the wrong word on a box.
    assert len(names) == 40
    assert (names[0], names[3], names[26], names[39]) == (
        "can_metal", "bottle_plastic", "rov_cable", "animal_starfish")
    assert CATALOGUE["seabed-yolox-s"].licence.startswith("AGPL-3.0-or-later (OpenNVR)")


def test_on_the_qualcomm_chip_the_seabed_profile_runs_the_compiled_build_when_it_is_there():
    out = apply_profile(dict(QC, DETECT_PROFILE="seabed"), everything, soc="QCS8275")
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/seabed-yolox-s-qcs8275/w8a8/model.onnx"
    assert out["DETECT_MODEL_ID"] == SEABED8
    assert (out["DETECT_DETECTOR"], out["DETECT_ONNX_INPUT"], out["DETECT_CONF"]) == ("yolox", "1280", "0.4")
    assert (out["DETECT_ONNX_BACKEND"], out["DETECT_ONNX_PROVIDERS"]) == ("ort", "QNNExecutionProvider:htp")
    # the same forty names in the same order: one set of camera assignments fits both
    assert out["DETECT_ONNX_LABELS"].split(",") == list(CATALOGUE["seabed-yolox-s"].labels)
    # never one of the models `auto` picks from
    assert all(SEABED8 not in rows["auto"] for rows in PROFILES.values())


def test_the_seabed_profile_falls_back_to_the_float_build(caplog):
    from detect_pipeline.profiles import camera_entry, profile_running, resolve

    env = dict(QC, DETECT_PROFILE="seabed")
    # not installed: every board today, the compiled file is not published
    with caplog.at_level(logging.INFO):
        assert resolve(env, _without_the_compiled_seabed_build, soc="QCS8275").id == "seabed-yolox-s"
    assert "is not installed" in caplog.text and "running YOLOX-s trained on underwater ROV footage" in caplog.text
    # another Qualcomm chip, then a file that is not the measured build
    assert resolve(env, everything, soc="QCS6490").id == "seabed-yolox-s"
    assert resolve(env, everything, soc="QCS8275", digest=lambda p: "0" * 64).id == "seabed-yolox-s"
    # a camera's own choice follows the same rule
    entry, problem = camera_entry("seabed", QC, _without_the_compiled_seabed_build, soc="QCS8275")
    assert problem is None and entry.id == "seabed-yolox-s"
    entry, problem = camera_entry("seabed", QC, everything, soc="QCS8275")
    assert problem is None and entry.id == SEABED8
    # nothing installed at all: the problem named is the float file's, the one anybody can fetch
    entry, problem = camera_entry("seabed", QC, nothing, soc="QCS8275")
    assert entry is None and "not installed" in problem and "qcs8275" not in problem
    assert "seabed-yolox-s-1280.onnx" in problem
    # both builds are the `seabed` profile to whoever asks what is running
    assert profile_running(CATALOGUE[SEABED8], QC) == "seabed"
    assert profile_running(CATALOGUE["seabed-yolox-s"], QC) == "seabed"
    assert profile_running(CATALOGUE["seabed-yolox-s"], {}) == "seabed"


def test_a_camera_can_choose_the_seabed_model_when_it_is_installed():
    from detect_pipeline.profiles import camera_entry

    entry, problem = camera_entry("seabed", {}, everything, soc="")
    assert problem is None and entry.id == "seabed-yolox-s"
    entry, problem = camera_entry("seabed", {}, nothing, soc="")
    assert entry is None and "not installed" in problem


# --- pool: the model for a camera over a swimming pool ---------------------

@pytest.mark.parametrize("hardware", [{}, QC])
def test_the_pool_profile_sets_the_yolox_family_and_its_four_names(hardware):
    out = apply_profile(dict(hardware, DETECT_PROFILE="pool"), everything)
    assert out["DETECT_DETECTOR"] == "yolox"
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/pool-yolox-s-640.onnx"
    assert out["DETECT_ONNX_INPUT"] == "640"
    assert out["DETECT_CONF"] == "0.4"
    assert out["DETECT_MODEL_ID"] == "pool-yolox-s"
    # The order is the model's: a name out of place calls a swimmer under
    # the water one at the surface.
    assert out["DETECT_ONNX_LABELS"] == "swimmer,swimmer_under,head,umpire"
    assert CATALOGUE["pool-yolox-s"].licence.startswith("AGPL-3.0-or-later (OpenNVR)")


def test_a_camera_can_choose_the_pool_model_when_it_is_installed():
    from detect_pipeline.profiles import camera_entry

    entry, problem = camera_entry("pool", {}, everything, soc="")
    assert problem is None and entry.id == "pool-yolox-s"
    entry, problem = camera_entry("pool", {}, nothing, soc="")
    assert entry is None and "not installed" in problem


# --- pool-underwater: the model for a camera under the water of a pool -----

@pytest.mark.parametrize("hardware", [{}, QC])
def test_the_underwater_pool_profile_sets_the_yolox_family_and_its_three_names(hardware):
    out = apply_profile(dict(hardware, DETECT_PROFILE="pool-underwater"), everything)
    assert out["DETECT_DETECTOR"] == "yolox"
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/pool-underwater-yolox-s-640.onnx"
    assert out["DETECT_ONNX_INPUT"] == "640"
    assert out["DETECT_CONF"] == "0.3"
    assert out["DETECT_MODEL_ID"] == "pool-underwater-yolox-s"
    # The order is the model's: a name out of place calls a swimmer drowning.
    assert out["DETECT_ONNX_LABELS"] == "swimming,struggling,drowning"
    assert CATALOGUE["pool-underwater-yolox-s"].licence.startswith("AGPL-3.0-or-later (OpenNVR)")


def test_a_camera_can_choose_the_underwater_pool_model_when_it_is_installed():
    from detect_pipeline.profiles import camera_entry

    entry, problem = camera_entry("pool-underwater", {}, everything, soc="")
    assert problem is None and entry.id == "pool-underwater-yolox-s"
    entry, problem = camera_entry("pool-underwater", {}, nothing, soc="")
    assert entry is None and "not installed" in problem


# --- pool-distress: a person at a pool named swimming or in distress -------

@pytest.mark.parametrize("hardware", [{}, QC])
def test_the_pool_distress_profile_sets_the_yolox_family_and_its_two_names(hardware):
    out = apply_profile(dict(hardware, DETECT_PROFILE="pool-distress"), everything)
    assert out["DETECT_DETECTOR"] == "yolox"
    assert out["DETECT_ONNX_MODEL"] == "/app/model_weights/pool-distress-yolox-s-640.onnx"
    assert out["DETECT_ONNX_INPUT"] == "640"
    assert out["DETECT_CONF"] == "0.3"
    assert out["DETECT_MODEL_ID"] == "pool-distress-yolox-s"
    # The order is the model's: a name out of place calls a swimmer in distress.
    assert out["DETECT_ONNX_LABELS"] == "swimming,distress"
    assert CATALOGUE["pool-distress-yolox-s"].licence.startswith("AGPL-3.0-or-later (OpenNVR)")


def test_a_camera_can_choose_the_pool_distress_model_when_it_is_installed():
    from detect_pipeline.profiles import camera_entry

    entry, problem = camera_entry("pool-distress", {}, everything, soc="")
    assert problem is None and entry.id == "pool-distress-yolox-s"
    entry, problem = camera_entry("pool-distress", {}, nothing, soc="")
    assert entry is None and "not installed" in problem
