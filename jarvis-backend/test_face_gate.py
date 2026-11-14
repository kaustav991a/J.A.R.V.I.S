"""G3 — harness for the pure-logic parts of the face gate (no camera, no cv2
model load): absence timing with a fake clock, cosine matching, stranger
confirmation, and the fast-path gesture-toggle regexes."""

from modules.face_gate import AbsenceTracker, StrangerConfirmer, cosine_best


def test_absence_needs_no_face_AND_no_motion():
    a = AbsenceTracker(absent_after_s=6.0)
    assert a.update(True, True, True, 0.0) is False      # owner there
    assert a.update(False, False, True, 3.0) is False    # head turned, typing
    assert a.update(False, False, True, 20.0) is False   # motion keeps presence
    assert a.update(False, False, False, 24.0) is False  # quiet, 4s < 6s
    assert a.update(False, False, False, 26.1) is True   # 6.1s quiet -> away


def test_absence_face_resets_timer():
    a = AbsenceTracker(absent_after_s=6.0)
    a.update(True, True, False, 0.0)
    assert a.update(False, False, False, 5.9) is False
    assert a.update(False, True, False, 6.5) is False    # any face resets
    assert a.update(False, False, False, 12.4) is False
    assert a.update(False, False, False, 12.6) is True


def test_absence_never_saw_anyone_never_locks():
    a = AbsenceTracker(absent_after_s=6.0)
    assert a.update(False, False, False, 100.0) is False
    assert a.update(False, False, False, 200.0) is False


def test_cosine_best_matches_owner():
    owner = [[1.0, 0.0, 0.0], [0.9, 0.1, 0.0]]
    assert cosine_best([1.0, 0.0, 0.0], owner) > 0.99          # same face
    assert cosine_best([0.0, 1.0, 0.0], owner) < 0.363         # stranger
    assert cosine_best([1.0, 0.0, 0.0], []) == -1.0            # empty db


# ---- StrangerConfirmer (the owner-flicker fix) ------------------------- #
# Live symptom being killed here: SFace flipped the owner to `stranger` on
# isolated checks (t+7.1/25.1/28.2/40.0 in one 60s run) while he was the only
# person in frame — once the desk locks, each of those was a Telegram snapshot
# of the owner himself.


def test_single_stranger_check_is_not_confirmed():
    s = StrangerConfirmer(needed=3.0)
    assert s.update(True, 0.0) is False          # one off-axis misread
    assert s.confirmed is False


def test_three_clear_stranger_checks_confirm():
    s = StrangerConfirmer(needed=3.0)
    assert s.update(True, 0.0) is False
    assert s.update(True, 0.5) is False
    assert s.update(True, 1.0) is True           # someone really is standing there
    assert s.update(True, 1.5) is True           # stays confirmed


def test_uncertain_checks_need_double_the_evidence():
    """A near-threshold face (probably the owner off-axis) counts half, so a
    2-second head turn at the locked 0.5s cadence still raises nothing."""
    s = StrangerConfirmer(needed=3.0)
    for i in range(5):                           # 5 checks = 2.5 evidence
        assert s.update(True, i * 0.5, uncertain=True) is False
    assert s.update(True, 2.5, uncertain=True) is True   # 6th = 3.0


def test_mixed_evidence_adds_up():
    s = StrangerConfirmer(needed=3.0)
    assert s.update(True, 0.0, uncertain=True) is False  # 0.5
    assert s.update(True, 0.5) is False                  # 1.5
    assert s.update(True, 1.0) is False                  # 2.5
    assert s.update(True, 1.5, uncertain=True) is True   # 3.0


def test_owner_or_empty_check_clears_the_streak():
    s = StrangerConfirmer(needed=3.0)
    s.update(True, 0.0)
    s.update(True, 0.5)
    assert s.update(False, 1.0) is False         # owner matched / nobody in frame
    assert s.evidence == 0.0
    assert s.update(True, 1.5) is False          # counting starts over
    assert s.update(True, 2.0) is False


def test_stale_sightings_do_not_accumulate():
    s = StrangerConfirmer(needed=3.0, window_s=3.0)
    assert s.update(True, 0.0) is False
    assert s.update(True, 60.0) is False         # a minute later = not one walk-up
    assert s.evidence == 1.0
    assert s.update(True, 60.5) is False
    assert s.update(True, 61.0) is True


def test_reset_clears_confirmation():
    s = StrangerConfirmer(needed=2.0)
    s.update(True, 0.0)
    assert s.update(True, 0.5) is True
    s.reset()
    assert s.confirmed is False
    assert s.update(True, 1.0) is False          # needs the full streak again


def test_fast_path_gesture_toggles_match():
    from modules import fast_path
    for phrase in ("hand control on", "jarvis, gesture control off",
                   "gestures on", "auto lock off", "enable autolock"):
        norm = fast_path._normalise(phrase)
        assert any(p.fullmatch(norm) for p, _ in fast_path._RULES), phrase


# ---- WP-3.4: named gallery + identify (fakes only, no cv2 model load) ---- #

import os
import tempfile


def _save(path, rows, name=None):
    import numpy as np
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if name is None:
        np.savez(path, embeddings=np.array(rows, dtype="float32"))
    else:
        np.savez(path, embeddings=np.array(rows, dtype="float32"), name=name)


def test_gallery_loads_named_identities_and_owner_file():
    from modules import face_gate as fg
    with tempfile.TemporaryDirectory() as d:
        owner = os.path.join(d, "owner_embeddings.npz")
        gal = os.path.join(d, "identities")
        _save(owner, [[1, 0, 0, 0]], name="KAUSTAV")
        _save(os.path.join(gal, "MARIA.npz"), [[0, 1, 0, 0], [0, 0.9, 0.1, 0]], name="MARIA")
        g = fg.load_gallery(gal, owner)
        assert set(g) == {"KAUSTAV", "MARIA"}, set(g)
        assert len(g["MARIA"]) == 2 and len(g["KAUSTAV"]) == 1


def test_missing_gallery_dir_and_owner_file_are_empty_not_errors():
    from modules import face_gate as fg
    with tempfile.TemporaryDirectory() as d:
        assert fg.load_gallery(os.path.join(d, "nope"), os.path.join(d, "none.npz")) == {}


def test_corrupt_gallery_files_are_skipped():
    import numpy as np
    from modules import face_gate as fg
    with tempfile.TemporaryDirectory() as d:
        gal = os.path.join(d, "identities")
        _save(os.path.join(gal, "GOOD.npz"), [[1, 0, 0, 0]], name="GOOD")
        with open(os.path.join(gal, "TRASH.npz"), "wb") as f:
            f.write(b"not an npz at all")
        np.savez(os.path.join(gal, "NOEMB.npz"), other=np.zeros(3))
        _save(os.path.join(gal, "EMPTY.npz"), np.zeros((0, 4)).tolist(), name="EMPTY")
        with open(os.path.join(gal, "bad name.npz"), "wb") as f:
            f.write(b"x")
        g = fg.load_gallery(gal, None)
        assert set(g) == {"GOOD"}, set(g)


def test_bad_owner_file_does_not_hide_the_gallery():
    from modules import face_gate as fg
    with tempfile.TemporaryDirectory() as d:
        owner = os.path.join(d, "owner.npz")
        with open(owner, "wb") as f:
            f.write(b"junk")
        gal = os.path.join(d, "identities")
        _save(os.path.join(gal, "MARIA.npz"), [[0, 1, 0, 0]])
        assert set(fg.load_gallery(gal, owner)) == {"MARIA"}


def test_identity_names_are_validated():
    from modules import face_gate as fg
    for ok in ("MARIA", "maria", "A1", "o_brien-2"):
        assert fg.valid_identity_name(ok), ok
    for bad in ("", "..", "a/b", "a\\b", "../x", "x.npz", "a b", "-x", "A" * 40, None, 5):
        assert not fg.valid_identity_name(bad), bad
    p = fg.gallery_path("maria", "G")
    assert p == os.path.join("G", "MARIA.npz"), p
    try:
        fg.gallery_path("../evil")
    except ValueError:
        pass
    else:
        raise AssertionError("traversal accepted")


class _FakeDet:
    def __init__(self, faces):
        self.faces = faces

    def setInputSize(self, size):
        pass

    def detect(self, frame):
        return 1, self.faces


class _FakeRec:
    """alignCrop returns the face row itself; feature() maps row[4:8] to the vector."""
    def alignCrop(self, frame, f):
        return f

    def feature(self, aligned):
        import numpy as np
        return np.array([aligned[4:8]], dtype="float32")


class _Frame:
    shape = (480, 640, 3)


def _gate_with(d, faces):
    from modules import face_gate as fg
    g = fg.FaceGate(owner_db=os.path.join(d, "owner.npz"),
                    gallery_dir=os.path.join(d, "identities"))
    g._detector, g._recognizer = _FakeDet(faces), _FakeRec()
    return g


def _row(x, y, w, h, vec):
    return [x, y, w, h] + list(vec) + [0.9]


def test_identify_names_known_faces_and_none_for_unknown():
    with tempfile.TemporaryDirectory() as d:
        _save(os.path.join(d, "owner.npz"), [[1, 0, 0, 0]], name="KAUSTAV")
        _save(os.path.join(d, "identities", "MARIA.npz"), [[0, 1, 0, 0]])
        faces = [_row(10, 10, 100, 100, [1, 0.05, 0, 0]),     # owner
                 _row(200, 10, 80, 80, [0, 1, 0.05, 0]),      # gallery name
                 _row(400, 10, 60, 60, [0, 0, 0, 1])]         # nobody
        out = _gate_with(d, faces).identify(_Frame())
        assert [o[0] for o in out] == ["KAUSTAV", "MARIA", None], out
        assert out[0][1] == (10.0, 10.0, 100.0, 100.0)
        assert out[0][2] > 0.9 and out[2][2] < 0.363


def test_identify_with_no_gallery_returns_unknown_faces():
    with tempfile.TemporaryDirectory() as d:
        out = _gate_with(d, [_row(5, 5, 50, 50, [1, 0, 0, 0])]).identify(_Frame())
        assert len(out) == 1 and out[0][0] is None


def test_identify_never_raises_and_picks_up_new_files():
    with tempfile.TemporaryDirectory() as d:
        g = _gate_with(d, [_row(5, 5, 50, 50, [0, 1, 0, 0])])
        assert g.identify(_Frame())[0][0] is None
        _save(os.path.join(d, "identities", "ZED.npz"), [[0, 1, 0, 0]])
        assert g.identify(_Frame())[0][0] == "ZED"             # hot-reloaded
        with open(os.path.join(d, "identities", "ZED.npz"), "wb") as f:
            f.write(b"corrupted later")
        assert g.identify(_Frame())[0][0] is None              # skipped, no raise

        class _Boom(_FakeDet):
            def detect(self, frame):
                raise RuntimeError("model fell over")
        g._detector = _Boom([])
        assert g.identify(_Frame()) == []


def test_owner_file_still_drives_check_as_before():
    """check()/_ensure() keep their contract: unavailable without an owner db."""
    from modules import face_gate as fg
    with tempfile.TemporaryDirectory() as d:
        g = fg.FaceGate(detect_model=os.path.join(d, "a.onnx"),
                        recog_model=os.path.join(d, "b.onnx"),
                        owner_db=os.path.join(d, "owner.npz"))
        res = g.check(_Frame())
        assert g.available is False and res.any_face is False and g.checks_ok == 0


if __name__ == "__main__":
    import sys
    import traceback

    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except Exception:
            failed += 1
            print(f"FAIL  {name}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed.")
    sys.exit(1 if failed else 0)
