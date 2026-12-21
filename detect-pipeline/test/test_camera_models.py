# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A camera's own detector profile: an extra model only when it is needed."""
import os

from detect_pipeline.camera_models import Built, CameraModels
from detect_pipeline.detector import DetectorPool, StubDetector
from detect_pipeline.profiles import camera_entry
from detect_pipeline.tuning import Tuning, parse_tuning

REPO_MODELS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")
M, S = "yolox-m-qcs8275-w8a8", "yolox-s-qcs8275-w8a8"


def qc(tmp_path, **more):
    return dict({"OPENNVR_ACCEL_FLAVOUR": "qualcomm", "DETECT_MODELS_DIR": REPO_MODELS,
                 "DETECT_WEIGHTS_DIR": str(tmp_path / "none")}, **more)


class Fake:
    def __init__(self, name):
        self.name = name

    def detect(self, crop):
        return [self.name]


def models(service=M, pool=0, loads=None, broken=()):
    loads = loads if loads is not None else []
    table = {"accurate": M, "fast": S}

    def build(profile):
        if profile not in table:
            return None, "not installed"
        entry = table[profile]

        def factory():
            loads.append(entry)
            return StubDetector() if entry in broken else Fake(entry)

        return Built(entry, f"summary of {entry}", factory, 640, entry), None

    return CameraModels(build, service, pool=pool), loads


def test_the_profile_is_parsed_described_and_restarts_the_worker():
    assert parse_tuning({"profile": "fast"}).profile == "fast"
    assert parse_tuning({"profile": "aerial"}).profile == "aerial"
    assert parse_tuning({"profile": "auto"}).profile is None        # auto is for the whole fleet
    assert parse_tuning({"profile": "turbo"}).profile is None
    assert parse_tuning({}).profile is None
    assert "profile=fast" in parse_tuning({"profile": "fast"}).describe()
    assert Tuning(profile="fast") != Tuning()                       # a spec change


def test_a_camera_without_a_choice_gets_the_services_detector():
    cm, loads = models()
    assert cm.for_camera("cam1", None) is None
    assert loads == [] and cm.report() == []


def test_choosing_the_model_the_service_runs_loads_nothing_extra():
    cm, loads = models(service=M)
    assert cm.for_camera("cam1", "accurate") is None
    assert loads == []
    assert cm.report() == [{"camera": "cam1", "profile": "accurate", "model": M, "problem": None}]


def test_another_model_is_loaded_once_and_shared_by_the_cameras_that_chose_it():
    cm, loads = models(service=M, pool=2)
    a, b = cm.for_camera("cam1", "fast"), cm.for_camera("cam2", "fast")
    assert isinstance(a.detector, DetectorPool) and a.detector is b.detector
    assert (a.model_size, a.model_id, a.entry_id) == (640, S, S)
    assert a.detector.detect(None) == [S]
    assert loads == [S]                       # the instance that proved it loads is the one used
    assert [r["model"] for r in cm.report()] == [S, S]


def test_without_a_pool_each_camera_gets_its_own_and_the_first_reuses_the_proof():
    cm, loads = models(service=M, pool=0)
    a, b = cm.for_camera("cam1", "fast"), cm.for_camera("cam2", "fast")
    assert a.detector is not b.detector and loads == [S, S]


def test_a_choice_that_cannot_run_keeps_the_camera_on_the_services_detector():
    cm, loads = models(service=M)
    assert cm.for_camera("cam1", "classic") is None
    assert cm.report()[0] == {"camera": "cam1", "profile": "classic", "model": None,
                              "problem": "not installed"}
    # A model that is there but does not load: the same, and asked only once.
    cm, loads = models(service=M, broken=(S,))
    assert cm.for_camera("cam1", "fast") is None and cm.for_camera("cam2", "fast") is None
    assert loads == [S]
    assert "did not load" in cm.report()[0]["problem"]


def test_the_report_follows_the_cameras_that_still_run_and_a_cleared_choice():
    cm, _ = models(service=M)
    cm.for_camera("cam1", "fast")
    cm.for_camera("cam2", "fast")
    assert [r["camera"] for r in cm.report({"cam2"})] == ["cam2"]
    cm.for_camera("cam2", None)
    assert [r["camera"] for r in cm.report()] == ["cam1"]


def test_the_catalogue_answers_for_one_cameras_profile(tmp_path):
    env = qc(tmp_path)
    assert camera_entry("fast", env, soc="QCS8275")[0].id == S
    assert camera_entry("accurate", env, soc="QCS8275")[0].id == M
    entry, problem = camera_entry("fast", env, soc="QCS6490")
    assert entry is None and "QCS6490" in problem
    entry, problem = camera_entry("fast", dict(env, DETECT_MODELS_DIR=str(tmp_path)), soc="QCS8275")
    assert entry is None and "not installed" in problem
    assert camera_entry("auto", env, soc="QCS8275")[0] is None
    assert camera_entry("turbo", env, soc="QCS8275")[0] is None


def test_the_builder_makes_the_detector_as_the_service_would(tmp_path):
    from detect_pipeline.run import camera_model_builder, config_from_env

    env = qc(tmp_path, DETECT_PROFILE="accurate", DETECT_CONF="0.4")
    service = config_from_env(env)
    seen = []
    build = camera_model_builder(env, service, soc="QCS8275",
                                 factory=lambda cfg: seen.append(cfg) or (lambda: Fake("x")))
    built, problem = build("fast")
    assert problem is None and built.entry_id == S and built.same_as_service is False
    assert built.model_size == 640
    cfg = seen[-1]
    assert cfg.detector == "yolox" and cfg.onnx_model.endswith("yolox-s-qcs8275/w8a8/model.onnx")
    assert cfg.detect_conf == 0.6                  # the entry's floor, not the leftover 0.4
    built, _ = build("accurate")
    assert built.same_as_service is True           # the model the service already runs
    assert build("fast")[0] is not None and build("turbo") == (None, "'turbo' is not a profile a camera can choose")


def test_on_hand_settings_the_same_model_is_still_not_loaded_twice():
    loads = []

    def build(profile):
        return Built("yolo26n", "YOLO26n", lambda: loads.append(1) or Fake("y"), 640, "yolo26n",
                     same_as_service=True), None

    cm = CameraModels(build, None)
    assert cm.for_camera("cam1", "classic") is None and loads == []


def test_the_manager_gives_a_worker_its_cameras_own_detector():
    from detect_pipeline.service import CameraSpec, WorkerManager

    cm, _ = models(service=M, pool=2)
    mgr = WorkerManager(provider=None, sink=None, detector_factory=lambda: Fake("service"),
                        model_size=320, model_id="service", camera_models=cm)
    own = mgr._default_factory(CameraSpec("cam1", "c", "rtsp://x/1", tuning=Tuning(profile="fast")), None)
    plain = mgr._default_factory(CameraSpec("cam2", "c", "rtsp://x/2"), None)
    assert (own.model_id, plain.model_id) == (S, "service")
    assert own.detector.detect(None) == [S]


def test_two_workers_asking_at_once_load_the_model_once():
    import threading
    import time

    loads = []

    def build(profile):
        def factory():
            time.sleep(0.05)
            loads.append(1)
            return Fake(S)
        return Built(S, "s", factory, 640, S), None

    cm = CameraModels(build, M, pool=2)
    threads = [threading.Thread(target=cm.for_camera, args=(f"cam{i}", "fast")) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert loads == [1] and len(cm.report()) == 6


def test_an_extra_model_never_takes_the_installs_model_name(tmp_path):
    from detect_pipeline.run import camera_model_builder, config_from_env

    env = qc(tmp_path, DETECT_PROFILE="accurate", DETECT_MODEL_ID="site-a")
    service = config_from_env(env)
    assert service.model_id == "site-a"
    build = camera_model_builder(env, service, soc="QCS8275", factory=lambda cfg: (lambda: Fake("x")))
    assert build("fast")[0].model_id == S


def test_a_camera_may_choose_every_profile_but_auto():
    # The two lists drifted once: core offered Aerial per camera and the
    # pipeline dropped it, so the camera silently stayed on the stock model.
    from detect_pipeline.profiles import PROFILE_NAMES
    from detect_pipeline.tuning import CAMERA_PROFILES

    assert set(CAMERA_PROFILES) == set(PROFILE_NAMES) - {"auto"}
    for name in CAMERA_PROFILES:
        assert parse_tuning({"profile": name}).profile == name


def test_a_profile_this_pipeline_does_not_know_is_said_once(caplog, monkeypatch):
    # A newer core offers a name an older pipeline lacks: the camera stays on
    # the system's detector, and the log says why, once, not on every poll.
    import detect_pipeline.tuning as tu
    monkeypatch.setattr(tu, "_UNKNOWN_SAID", set())
    with caplog.at_level("WARNING", logger=tu.log.name):
        for _ in range(3):
            assert tu.parse_tuning({"profile": "underwater"}).profile is None
    said = [r for r in caplog.records if "does not offer" in r.getMessage()]
    assert len(said) == 1 and "'underwater'" in said[0].getMessage()


def test_a_model_no_camera_runs_any_more_is_listed_as_idle_and_said_once(caplog):
    """Seen on a Ventuno Q: three extra models took NPU memory from 83 to
    354 MiB and kept it after every camera had gone back to the system's
    model. That is the rule (unloading on the NPU can leave buffers
    behind); what was missing was any sign of it."""
    import logging

    cm, loads = models(service=M, pool=2)
    assert cm.idle() == []
    cm.for_camera("cam1", "fast")
    cm.for_camera("cam2", "fast")
    assert cm.idle() == []                                     # in use
    with caplog.at_level(logging.INFO, logger="detect_pipeline.camera_models"):
        cm.for_camera("cam1", None)
        assert cm.idle() == [] and "stays loaded" not in caplog.text    # cam2 still runs it
        cm.for_camera("cam2", None)
        cm.for_camera("cam2", None)                            # asked again: not said twice
    assert cm.idle() == [{"model": S, "summary": f"summary of {S}"}]
    assert caplog.text.count("stays loaded") == 1
    assert f"summary of {S}" in caplog.text

    cm.for_camera("cam3", "fast")                              # in use again: no second load
    assert cm.idle() == [] and loads == [S]
    with caplog.at_level(logging.INFO, logger="detect_pipeline.camera_models"):
        cm.for_camera("cam3", None)
    assert caplog.text.count("stays loaded") == 2              # idle again is said again


def test_a_removed_cameras_model_is_idle_and_the_systems_model_never_is():
    cm, _ = models(service=M)
    cm.for_camera("cam1", "fast")
    cm.for_camera("cam2", "accurate")                          # the model the service runs
    assert cm.idle({"cam1", "cam2"}) == []
    # cam1 was deleted: its worker is gone, nobody told the models.
    assert cm.idle({"cam2"}) == [{"model": S, "summary": f"summary of {S}"}]
    cm.for_camera("cam2", None)
    assert [m["model"] for m in cm.idle(set())] == [S]         # never the service's own


def test_a_model_that_did_not_load_is_not_listed_as_idle():
    cm, _ = models(service=M, broken=(S,))
    assert cm.for_camera("cam1", "fast") is None
    cm.for_camera("cam1", None)
    assert cm.idle() == []
