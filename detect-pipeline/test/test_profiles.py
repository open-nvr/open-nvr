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

QC = {"OPENNVR_ACCEL_FLAVOUR": "qualcomm"}
everything = lambda _p: True       # noqa: E731
nothing = lambda _p: False         # noqa: E731


def test_no_profile_changes_nothing():
    env = {"DETECT_DETECTOR": "onnx", "DETECT_CONF": "0.4", "DETECT_ONNX_INPUT": "640"}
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
    assert cpu["DETECT_ONNX_INPUT"] == "416" and cpu["DETECT_CONF"] == "0.6"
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
