import shutil

import pytest

from reelgen.config import Config
from reelgen.pipeline import Pipeline, ProviderSet
from reelgen.store import Store

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "store" / "reelgen.db")
    yield s
    s.close()


@pytest.fixture
def pipe(store):
    return Pipeline(store, Config())


def fake_pipe(store, cfg=None, **kw):
    from reelgen.providers.fakes import FakeClaude, FakeImage, FakeVideo, FakeVoice

    ps = ProviderSet(planner="claude", planner_provider=kw.get("planner", FakeClaude()), image=kw.get("image", FakeImage()),
                     voice=kw.get("voice", FakeVoice()), motion=kw.get("motion", FakeVideo()),
                     labels={"planner": "fake", "image": "fake", "voice": "fake", "motion": "fake"}, test_fakes=True)
    return Pipeline(store, cfg or Config(), providers=ps, sleep=lambda s: None), ps
