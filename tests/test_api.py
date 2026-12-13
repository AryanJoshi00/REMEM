"""API, auth, idempotency, persistence and LLM-validation tests (spec 25). The LLM is always stubbed."""
import json

import pytest
from fastapi.testclient import TestClient

from backend import auth, config, db, llm, main

NOTE = ("Photosynthesis is the process by which plants convert light energy into chemical energy stored in glucose.\n\n"
        "Chlorophyll is the green pigment in chloroplasts that absorbs light, mainly in the red and blue wavelengths.")


PROFILE = {"full_name": "Test Person", "contact": "test@example.com", "age": 21, "known_topics": []}


def fake_llm(prompt):
    qs = [{"stem": f"Question number {i} about the concept?", "options": ["alpha", "beta", "gamma", "delta"], "correct_index": i % 4} for i in range(11)]
    return json.dumps({"concepts": [
        {"name": "Photosynthesis", "source_span": "plants convert light energy into chemical energy", "questions": qs},
        {"name": "Chlorophyll", "source_span": "the green pigment in chloroplasts that absorbs light", "questions": [dict(q, stem=q["stem"] + " (chl)") for q in qs]}]})


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(llm, "_call_gemini", fake_llm)
    monkeypatch.setattr(config, "LLM_MIN_INTERVAL_S", 0)
    clock = {"t": 1_800_000_000_000}
    monkeypatch.setattr(main, "now_ms", lambda: clock["t"])
    db.init_db()
    with db.session() as conn:
        auth.create_user(conn, "p01", "pw-for-p01!", "student")
        auth.create_user(conn, "p02", "pw-for-p02!", "student")
        auth.create_user(conn, "demo", "demo-pass-1", "demo")
    c = TestClient(main.app)
    c.clock = clock
    return c


def login(c, user, pw, consent=True):
    r = c.post("/api/auth/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    h = {"Authorization": "Bearer " + r.json()["token"]}
    if consent:
        c.post("/api/auth/profile", json=PROFILE, headers=h)                 # students fill in the sign-up form before consent
        assert c.post("/api/auth/consent", headers=h).status_code == 200
    return h


def make_concepts(c, h):
    r = c.post("/api/notes", json={"title": "Bio", "text": NOTE}, headers=h)
    assert r.status_code == 200
    s = c.get(f"/api/notes/{r.json()['note_id']}", headers=h).json()
    assert s["status"] == "done", s
    return s["concepts"]


def answer(c, h, cid, correct_wanted=True, key=None):
    q = c.get(f"/api/question/next?concept={cid}", headers=h).json()
    with db.session() as conn:
        ci = conn.execute("SELECT correct_idx FROM questions WHERE question_id=?", (q["question_id"],)).fetchone()[0]
    idx = ci if correct_wanted else (ci + 1) % 4
    return c.post("/api/respond", json={"question_id": q["question_id"], "chosen_index": idx, "rt_ms": 8000, "idem_key": key or f"k-{q['question_id']}-{c.clock['t']}"}, headers=h)


def test_health_and_auth_required(client):
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/due").status_code == 401
    assert client.post("/api/auth/login", json={"username": "p01", "password": "nope"}).status_code == 401


def test_password_hashed_not_plaintext(client):
    with db.session() as conn:
        row = conn.execute("SELECT pw_hash, salt FROM users WHERE username='p01'").fetchone()
    assert b"pw-for-p01" not in bytes(row["pw_hash"]) and len(row["salt"]) == 16


def test_login_rate_limit(client):
    for _ in range(5):
        client.post("/api/auth/login", json={"username": "p02", "password": "bad"})
    assert client.post("/api/auth/login", json={"username": "p02", "password": "pw-for-p02!"}).status_code == 429
    auth._failed.clear()


def test_consent_required_before_data(client):
    h = login(client, "p01", "pw-for-p01!", consent=False)
    assert client.get("/api/due", headers=h).status_code == 403
    assert client.post("/api/notes", json={"title": "x", "text": NOTE}, headers=h).status_code == 403


def test_notes_to_quiz_flow_and_variants(client):
    h = login(client, "p01", "pw-for-p01!")
    cs = make_concepts(client, h)
    assert len(cs) == 2
    with db.session() as conn:
        n = conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
        finals = conn.execute("SELECT COUNT(*) FROM questions WHERE is_final_test=1").fetchone()[0]
    assert n == 22 and finals == 6                                       # per concept: 4 easier + 4 harder practice + 3 for the Remem Test
    due = client.get("/api/due", headers=h).json()
    assert len(due["new"]) == 2 and due["due"] == []


def test_respond_updates_state_schedule_and_is_idempotent(client):
    h = login(client, "p01", "pw-for-p01!")
    cid = make_concepts(client, h)[0]["concept_id"]
    r1 = answer(client, h, cid, True, key="same-key-1")
    assert r1.status_code == 200 and r1.json()["correct"] is True and r1.json()["next_due_in_days"] > 0
    r2 = answer(client, h, cid, True, key="same-key-1")           # retried request
    assert r2.json() == r1.json()
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM responses").fetchone()[0] == 1
    assert 0 < r1.json()["mastery"] < 1 and r1.json()["stability_days"] > 0


def test_due_after_time_passes_and_review_logs_prediction(client):
    h = login(client, "p01", "pw-for-p01!")
    cid = make_concepts(client, h)[0]["concept_id"]
    r = answer(client, h, cid, True)
    wait = r.json()["next_due_in_days"] + 1
    client.clock["t"] += int(wait * config.MS_PER_DAY)
    due = client.get("/api/due", headers=h).json()
    assert any(d["concept_id"] == cid for d in due["due"])
    answer(client, h, cid, True)
    with db.session() as conn:
        row = conn.execute("SELECT pred_R, elapsed_days, mode, was_due FROM responses ORDER BY response_id DESC LIMIT 1").fetchone()
    assert row["mode"] == "review" and 0 < row["pred_R"] <= 1 and row["elapsed_days"] > 0 and row["was_due"] == 1


def test_failed_answer_lowers_mastery_more_than_correct(client):
    h = login(client, "p01", "pw-for-p01!")
    a, b = [c["concept_id"] for c in make_concepts(client, h)]
    good = answer(client, h, a, True).json(); bad = answer(client, h, b, False).json()
    assert bad["mastery"] < good["mastery"]


def test_user_cannot_access_other_users_data(client):
    h1 = login(client, "p01", "pw-for-p01!"); h2 = login(client, "p02", "pw-for-p02!")
    cid = make_concepts(client, h1)[0]["concept_id"]
    assert client.get(f"/api/question/next?concept={cid}", headers=h2).status_code == 404
    assert client.get(f"/api/explain/{cid}", headers=h2).status_code == 404


def test_theta_slider_only_for_demo(client):
    hs = login(client, "p01", "pw-for-p01!"); hd = login(client, "demo", "demo-pass-1")
    cs, cd = make_concepts(client, hs)[0]["concept_id"], make_concepts(client, hd)[0]["concept_id"]
    answer(client, hs, cs, True); answer(client, hd, cd, True)
    s = client.get(f"/api/retention/{cs}?theta=0.6", headers=hs).json()
    d_lo = client.get(f"/api/retention/{cd}?theta=0.6", headers=hd).json()
    d_hi = client.get(f"/api/retention/{cd}?theta=0.95", headers=hd).json()
    assert s["theta"] == config.THETA                                  # student cannot change it
    assert d_lo["theta"] == 0.6 and d_lo["model_review_day"] > d_hi["model_review_day"]


def test_note_quota_and_flag_excludes_question(client, monkeypatch):
    monkeypatch.setattr(config, "NOTES_PER_DAY", 1)
    h = login(client, "p01", "pw-for-p01!")
    cid = make_concepts(client, h)[0]["concept_id"]
    assert client.post("/api/notes", json={"title": "again", "text": NOTE}, headers=h).status_code == 429
    q = client.get(f"/api/question/next?concept={cid}", headers=h).json()
    assert client.post("/api/flag", json={"question_id": q["question_id"]}, headers=h).status_code == 200
    seen = {client.get(f"/api/question/next?concept={cid}", headers=h).json()["question_id"] for _ in range(1)}
    assert q["question_id"] not in seen


def test_final_test_closed_by_default(client):
    h = login(client, "p01", "pw-for-p01!")
    cid = make_concepts(client, h)[0]["concept_id"]
    assert client.get(f"/api/question/next?concept={cid}&final=1", headers=h).status_code == 403


def test_state_survives_restart(client):
    h = login(client, "p01", "pw-for-p01!")
    cid = make_concepts(client, h)[0]["concept_id"]
    answer(client, h, cid, True)
    c2 = TestClient(main.app)                                          # new client, same DB file
    assert c2.get("/api/concepts", headers=h).json()["concepts"][0]["n_responses"] == 1


# ------------------------------------------------------------------ LLM validation (spec 21.2)
def _concept(**kw):
    q = [{"stem": f"Question number {i} here?", "options": ["a1", "b1", "c1", "d1"], "correct_index": 0} for i in range(11)]
    base = {"name": "Topic", "source_span": "plants convert light energy", "questions": q}
    base.update(kw)
    return {"concepts": [base]}


def test_llm_validation_rejects_bad_outputs():
    chunk = "Plants convert light energy into chemical energy."
    assert len(llm.validate_chunk(_concept(), chunk)) == 1
    assert llm.validate_chunk(_concept(source_span="this quote is not in the notes at all"), chunk) == []     # grounding
    bad_opts = _concept(); bad_opts["concepts"][0]["questions"][0]["options"] = ["x", "x", "y", "z"]
    with pytest.raises(Exception):
        llm.validate_chunk(bad_opts, chunk)                                                                    # duplicate options
    bad_idx = _concept(); bad_idx["concepts"][0]["questions"][0]["correct_index"] = 4
    with pytest.raises(Exception):
        llm.validate_chunk(bad_idx, chunk)
    few = _concept(questions=_concept()["concepts"][0]["questions"][:3])
    assert llm.validate_chunk(few, chunk) == []                                                                # too few variants


def test_llm_failure_marks_note_failed_not_crash(client, monkeypatch):
    def boom(_):
        raise RuntimeError("LLM HTTP 500")
    monkeypatch.setattr(llm, "_call_gemini", boom)
    h = login(client, "p01", "pw-for-p01!")
    r = client.post("/api/notes", json={"title": "x", "text": NOTE}, headers=h)
    s = client.get(f"/api/notes/{r.json()['note_id']}", headers=h).json()
    assert s["status"] == "failed" and "key" not in (s["error"] or "").lower()


def test_backup_is_consistent_and_rotates(client, tmp_path):
    from backend import backup_db
    h = login(client, "p01", "pw-for-p01!")
    cid = make_concepts(client, h)[0]["concept_id"]
    answer(client, h, cid, True)
    import sqlite3, time
    paths = []
    for _ in range(3):
        paths.append(backup_db.backup(tmp_path / "bk", keep=2)); time.sleep(1.1)
    assert len(list((tmp_path / "bk").glob("remem_*.db"))) == 2          # rotation keeps newest 2
    con = sqlite3.connect(paths[-1])
    assert con.execute("SELECT COUNT(*) FROM responses").fetchone()[0] == 1 and con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 3
    con.close()


def test_topics_balanced_suggestions_and_creation(client, monkeypatch):

    def fake_topic_llm(prompt):
        chunk = prompt.split('NOTES:')[-1].split('"""')[1]
        words = chunk.split()
        qs = [{"stem": f"Question number {i} about it?", "options": ["alpha", "beta", "gamma", "delta"], "correct_index": i % 4} for i in range(11)]
        return json.dumps({"concepts": [{"name": "Idea " + words[0], "source_span": " ".join(words[:8]), "questions": qs}]})
    monkeypatch.setattr(llm, "_call_gemini", fake_topic_llm)
    ha = login(client, "p01", "pw-for-p01!")
    hb = login(client, "p02", "pw-for-p02!")
    ta = client.get("/api/topics", headers=ha).json()
    assert len(ta["topics"]) == 6 and "text" not in ta["topics"][0]
    sug_a = ta["suggested"]
    r = client.post("/api/notes/topic", json={"topic_id": sug_a}, headers=ha)
    assert r.status_code == 200
    assert client.get(f"/api/notes/{r.json()['note_id']}", headers=ha).json()["status"] == "done"
    with db.session() as conn:
        assert conn.execute("SELECT topic_id FROM notes WHERE note_id=?", (r.json()["note_id"],)).fetchone()[0] == sug_a
    # the second user is steered to a different (less chosen) topic; the first user's chosen topic is marked done
    tb = client.get("/api/topics", headers=hb).json()
    assert tb["suggested"] != sug_a
    ta2 = client.get("/api/topics", headers=ha).json()
    assert [t["done"] for t in ta2["topics"] if t["id"] == sug_a] == [True] and ta2["suggested"] != sug_a
    assert client.post("/api/notes/topic", json={"topic_id": "nope"}, headers=ha).status_code == 404
    # the reading page gets the full text before any quiz exists, and is locked once the quiz is made
    other = next(t["id"] for t in ta2["topics"] if not t["done"])
    full = client.get(f"/api/topics/{other}", headers=ha).json()
    assert full["id"] == other and len(full["text"]) > 500 and full["done"] is False and full["last_read"] is False
    locked = client.get(f"/api/topics/{sug_a}", headers=ha)
    assert locked.status_code == 403 and "Remem Test" in locked.json()["detail"]
    assert [t["reading"] for t in ta2["topics"] if t["id"] == sug_a] == ["locked"]
    assert client.get("/api/topics/nope", headers=ha).status_code == 404
    assert client.get(f"/api/topics/{sug_a}").status_code in (401, 403)
    cid = client.get(f"/api/notes/{r.json()['note_id']}", headers=ha).json()["concepts"][0]["concept_id"]
    assert client.get(f"/api/question/next?concept={cid}", headers=ha).json()["topic_id"] == sug_a


def test_signup_form_comes_before_consent_and_steers_suggestions(client):
    h = login(client, "p01", "pw-for-p01!", consent=False)
    assert client.post("/api/auth/login", json={"username": "p01", "password": "pw-for-p01!"}).json()["profile_ok"] is False
    assert client.post("/api/auth/consent", headers=h).status_code == 400                      # form first
    form = client.get("/api/auth/profile", headers=h).json()
    assert form["done"] is False and len(form["topics"]) == 6 and form["topics"][0]["title"] == "Korean Hangul"
    assert form["consent_ok"] is False and form["name"] is None                                  # the app uses these to keep the sign-up steps in order
    bad = dict(PROFILE, age=3)
    assert client.post("/api/auth/profile", json=bad, headers=h).status_code == 422
    assert client.post("/api/auth/profile", json=dict(PROFILE, known_topics=["how_gps_works", "nope"]), headers=h).status_code == 200
    assert client.post("/api/auth/login", json={"username": "p01", "password": "pw-for-p01!"}).json()["profile_ok"] is True
    assert client.post("/api/auth/consent", headers=h).status_code == 200
    form = client.get("/api/auth/profile", headers=h).json()
    assert form["done"] is True and form["consent_ok"] is True and form["name"] == "Test Person"     # the name shown on Me
    with db.session() as conn:
        row = conn.execute("SELECT full_name, age, known_topics FROM profiles").fetchone()
    assert row["full_name"] == "Test Person" and json.loads(row["known_topics"]) == ["how_gps_works"]   # unknown ids are dropped
    t = client.get("/api/topics", headers=h).json()
    assert [x["known"] for x in t["topics"] if x["id"] == "how_gps_works"] == [True]
    for _ in range(6):                                                                         # a known topic is never the suggestion
        assert t["suggested"] != "how_gps_works"
    assert client.post("/api/auth/login", json={"username": "demo", "password": "demo-pass-1"}).json()["profile_ok"] is False   # test accounts see the full flow too


def test_old_database_gets_topic_column(tmp_path):
    import sqlite3
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE notes (note_id INTEGER PRIMARY KEY, user_id INT, title TEXT, text TEXT, status TEXT, error TEXT, created_at INT)")
    c.commit(); c.close()
    db.init_db(p)
    assert "topic_id" in {r[1] for r in sqlite3.connect(p).execute("PRAGMA table_info(notes)")}


def test_plural_and_explanations_are_plain_language():
    from backend import engine
    assert engine.plural(1, "day") == "1 day" and engine.plural(2, "day") == "2 days"
    assert engine.plural(3.0, "day", 1) == "3 days" and engine.plural(1.04, "day", 1) == "1 day" and engine.plural(2.7, "day", 1) == "2.7 days"
    for short in (True, False):
        for txt in (engine.explain("X", 1.0, 0.85, 1, 0.0, 3.0, short), engine.explain("X", 0.6, 0.85, 3, 2.5, 3.0, short)):
            assert "(s)" not in txt


def test_retention_axis_fits_next_review(client):
    h = login(client, "p01", "pw-for-p01!")
    cs = make_concepts(client, h)
    assert answer(client, h, cs[0]["concept_id"], True).status_code == 200
    r = client.get(f"/api/retention/{cs[0]['concept_id']}", headers=h).json()
    horizon = r["points"][-1]["day"]
    assert horizon % 4 == 0 and 8 <= horizon <= 364
    assert horizon >= 2.9 * r["next_review_day"] or horizon == 364      # the decision point sits well inside the plot
    assert horizon <= 3 * r["next_review_day"] + 8                     # and the axis is not stretched far beyond it


def test_security_headers_and_no_public_docs(client):
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert client.get("/docs").status_code in (404, 405) and client.get("/openapi.json").status_code == 404
    assert client.get("/api/docs").status_code == 404 and client.get("/api/openapi.json").status_code == 404


def test_admin_snapshot_reset_final_switch_and_access(client):
    hs = login(client, "p01", "pw-for-p01!")
    with db.session() as conn:
        auth.create_user(conn, "boss", "boss-pass-12", "admin")
    ha = login(client, "boss", "boss-pass-12", consent=False)
    # students cannot use admin routes
    for path in ("/api/admin/accounts", "/api/admin/snapshot", "/api/admin/final-test"):
        assert client.get(path, headers=hs).status_code == 403
    assert client.post("/api/admin/reset", json={"confirm": "RESET", "usernames": ["p01"]}, headers=hs).status_code == 403
    cs = make_concepts(client, hs)
    assert answer(client, hs, cs[0]["concept_id"], True).status_code == 200
    accts = {a["username"]: a for a in client.get("/api/admin/accounts", headers=ha).json()["accounts"]}
    assert accts["p01"]["answers"] == 1 and accts["p01"]["concepts"] == 2
    # the snapshot is a real database without credentials
    snap = client.get("/api/admin/snapshot", headers=ha)
    assert snap.status_code == 200
    import sqlite3, tempfile, os
    fd, path = tempfile.mkstemp(suffix=".db"); os.close(fd)
    open(path, "wb").write(snap.content)
    c = sqlite3.connect(path)
    assert c.execute("SELECT COUNT(*) FROM responses").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    assert all(bytes(r[0]) == b"\x00" for r in c.execute("SELECT pw_hash FROM users"))
    c.close(); os.remove(path)
    # reset needs the phrase, an account, and leaves the account usable
    assert client.post("/api/admin/reset", json={"confirm": "yes", "usernames": ["p01"]}, headers=ha).status_code == 400
    assert client.post("/api/admin/reset", json={"confirm": "RESET", "usernames": []}, headers=ha).status_code == 400
    assert client.post("/api/admin/reset", json={"confirm": "RESET", "usernames": ["nobody"]}, headers=ha).status_code == 404
    r = client.post("/api/admin/reset", json={"confirm": "RESET", "usernames": ["p01"]}, headers=ha).json()
    assert r["answers"] == 1 and r["concepts"] == 2 and r["notes"] == 1 and r["accounts"] == 1
    assert client.get("/api/due", headers=hs).json()["new"] == []                     # still signed in and consented, but empty
    accts = {a["username"]: a for a in client.get("/api/admin/accounts", headers=ha).json()["accounts"]}
    assert accts["p01"]["answers"] == 0 and accts["p01"]["notes"] == 0 and accts["p01"]["consented"]
    # final test: closed -> open -> one question per concept -> answers recorded and not repeated
    cs = make_concepts(client, hs)
    assert client.get("/api/final", headers=hs).json() == {"open": False, "items": []}
    assert client.post("/api/admin/final-test", json={"open": True}, headers=ha).json() == {"open": True}
    fin = client.get("/api/final", headers=hs).json()
    assert fin["open"] and len(fin["items"]) == 2
    assert client.get("/api/due", headers=hs).json()["final"] == {"open": True, "total": 6, "answered": 0, "finished": False, "remaining": 6}
    q = client.get(f"/api/question/next?concept={fin['items'][0]['concept_id']}&final=1", headers=hs).json()
    r = client.post("/api/respond", json={"question_id": q["question_id"], "chosen_index": 0, "rt_ms": 5000, "idem_key": "final-key-1"}, headers=hs)
    assert r.status_code == 200 and "correct" in r.json()
    assert len(client.get("/api/final", headers=hs).json()["items"]) == 2               # that concept still has two unseen questions
    again = client.post("/api/respond", json={"question_id": q["question_id"], "chosen_index": 1, "rt_ms": 5000, "idem_key": "final-key-2"}, headers=hs)
    assert again.status_code == 409                                                   # a final question cannot be answered twice
    assert client.post("/api/respond", json={"question_id": q["question_id"], "chosen_index": 0, "rt_ms": 5000, "idem_key": "final-key-1"}, headers=hs).status_code == 200   # same key = replay
    assert client.post("/api/admin/final-test", json={"open": False}, headers=ha).json() == {"open": False}
    assert client.get(f"/api/question/next?concept={fin['items'][1]['concept_id']}&final=1", headers=hs).status_code == 403


def test_resequence_gives_admin_zero_and_keeps_data_linked(tmp_path):
    from backend import admin_create_user as acu
    p = tmp_path / "r.db"
    db.init_db(p)
    with db.session(p) as conn:
        a = auth.create_user(conn, "aryan", "x", "admin")
        u1 = auth.create_user(conn, "user02", "x", "student")
        u2 = auth.create_user(conn, "user01", "x", "student")
        conn.execute("INSERT INTO notes(user_id,title,text,status,created_at) VALUES (?,?,?,?,1)", (u1, "n", "t", "done"))
        conn.execute("INSERT INTO audit(ts,user_id,event) VALUES (1,?,'e')", (u2,))
        changed = acu.resequence(conn)
    with db.session(p) as conn:
        ids = {r["username"]: r["user_id"] for r in conn.execute("SELECT * FROM users")}
        assert ids == {"aryan": 0, "user01": 1, "user02": 2}
        assert conn.execute("SELECT user_id FROM notes").fetchone()[0] == 2        # the note followed user02
        assert conn.execute("SELECT user_id FROM audit").fetchone()[0] == 1        # and the audit row followed user01
        assert acu.resequence(conn) == []                                          # idempotent
        nid = auth.create_user(conn, "user03", "x", "student")
        assert nid == 3


def test_dashboard_server_client_end_to_end(client, tmp_path):
    from eval_dashboard.server import Server, ServerError
    hs = login(client, "p01", "pw-for-p01!")
    with db.session() as conn:
        auth.create_user(conn, "boss2", "boss-pass-22", "admin")
    srv = Server("", http=client)
    with pytest.raises(ServerError):
        srv.login("p01", "pw-for-p01!")                                    # a student is not an admin
    srv.login("boss2", "boss-pass-22")
    cs = make_concepts(client, hs)
    assert answer(client, hs, cs[0]["concept_id"], True).status_code == 200
    live = tmp_path / "pilot" / "remem_live.db"
    assert srv.download_snapshot(live) == live and live.exists() and not (live.parent / "backups").exists()   # no dated copies by default
    dated = srv.download_snapshot(live, keep_dated=2)
    assert dated.parent.name == "backups" and dated.exists()
    assert {a["username"]: a["answers"] for a in srv.accounts()}["p01"] == 1
    assert srv.set_final(True) is True and srv.final_open() is True
    r = srv.reset(["p01"])
    assert r["answers"] == 1
    with pytest.raises(ServerError):
        srv.reset(["nobody"])


def test_password_change_signs_out_other_devices_but_not_this_one(client):
    h1 = login(client, "p01", "pw-for-p01!")
    h2 = login(client, "p01", "pw-for-p01!", consent=False)                     # a second device
    assert client.get("/api/due", headers=h2).status_code == 200
    r = client.post("/api/auth/password", json={"old_password": "pw-for-p01!", "new_password": "a-brand-new-pass-1"}, headers=h1)
    assert r.status_code == 200
    assert client.get("/api/due", headers=h1).status_code == 200                 # the device that changed it stays signed in
    assert client.get("/api/due", headers=h2).status_code == 401                 # the other device must sign in again
    assert client.post("/api/auth/login", json={"username": "p01", "password": "a-brand-new-pass-1"}).status_code == 200


def test_cli_password_reset_signs_the_account_out_everywhere(client):
    from backend import admin_create_user as acu
    h = login(client, "p01", "pw-for-p01!")
    other = login(client, "p02", "pw-for-p02!")
    with db.session() as conn:
        assert acu.reset_password(conn, "p01", "reset-pass-123") is True
        assert acu.reset_password(conn, "nobody", "x") is False
    assert client.get("/api/due", headers=h).status_code == 401
    assert client.get("/api/due", headers=other).status_code == 200              # other accounts are untouched
    assert client.post("/api/auth/login", json={"username": "p01", "password": "reset-pass-123"}).status_code == 200


def test_unknown_username_costs_the_same_password_check(client, monkeypatch):
    calls = []
    real = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    assert client.post("/api/auth/login", json={"username": "no-such-user", "password": "whatever-123"}).status_code == 401
    assert len(calls) == 1                                                        # the dummy check ran
    calls.clear()
    assert client.post("/api/auth/login", json={"username": "p01", "password": "wrong-pass-123"}).status_code == 401
    assert len(calls) == 1                                                        # a real user costs exactly one check too
    assert client.post("/api/auth/login", json={"username": "p01", "password": "pw-for-p01!"}).status_code == 200


def test_expired_sessions_are_removed_at_login(client):
    with db.session() as conn:
        uid = conn.execute("SELECT user_id FROM users WHERE username='p01'").fetchone()[0]
        conn.execute("INSERT INTO sessions(token_hash,user_id,expires_at) VALUES ('old1',?,1000)", (uid,))
        conn.execute("INSERT INTO sessions(token_hash,user_id,expires_at) VALUES ('old2',?,2000)", (uid,))
    login(client, "p01", "pw-for-p01!")
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions WHERE token_hash IN ('old1','old2')").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] >= 1      # the new session is there


def test_dashboard_refuses_plain_http_except_local():
    from eval_dashboard.server import Server
    for ok in ("https://example.org", "http://localhost:8765", "http://127.0.0.1:8000", ""):
        Server(ok)
    for bad in ("http://example.org", "ftp://example.org", "example.org"):
        with pytest.raises(ValueError):
            Server(bad)


def _set_arm(cid, arm):
    with db.session() as conn:
        conn.execute("UPDATE concepts SET arm=? WHERE concept_id=?", (arm, cid))


def test_sitting_asks_each_practice_question_once_then_stops(client):
    h = login(client, "p01", "pw-for-p01!")
    cid = make_concepts(client, h)[0]["concept_id"]
    seen = []
    for i in range(llm.N_PRACTICE):                                 # the older per-concept route: every practice question once
        q = client.get(f"/api/question/next?concept={cid}", headers=h).json()
        assert q["done"] is False and (q["position"], q["total"]) == (i + 1, llm.N_PRACTICE)
        seen.append(q["question_id"])
        assert answer(client, h, cid, True).status_code == 200
        client.clock["t"] += 20_000
    assert len(set(seen)) == llm.N_PRACTICE
    end = client.get(f"/api/question/next?concept={cid}", headers=h).json()
    assert end["done"] is True and end["answered"] == llm.N_PRACTICE and end["next_due_in_days"] > 0
    again = client.post("/api/respond", json={"question_id": seen[0], "chosen_index": 0, "rt_ms": 5000, "idem_key": "repeat-1"}, headers=h)
    assert again.status_code == 409                                 # a stale second tab cannot sneak a repeat in either
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM responses").fetchone()[0] == llm.N_PRACTICE
    client.clock["t"] += config.SESSION_GAP_MS + 1                  # a later sitting may ask them again
    assert client.get(f"/api/question/next?concept={cid}", headers=h).json()["position"] == 1


@pytest.mark.parametrize("arm, days", [("sm2", 1.0), ("fixed", config.FIXED_INTERVAL_DAYS)])
def test_baseline_schedules_move_once_per_sitting(client, arm, days):
    h = login(client, "p01", "pw-for-p01!")
    cid = make_concepts(client, h)[0]["concept_id"]
    _set_arm(cid, arm)
    t0 = client.clock["t"]
    for _ in range(4):
        r = answer(client, h, cid, True).json()
        client.clock["t"] += 15_000
    with db.session() as conn:
        st = conn.execute("SELECT * FROM state WHERE concept_id=?", (cid,)).fetchone()
    assert st["n_sessions"] == 1 and st["n_responses"] == 4
    assert st["sm2_reps"] == 1 and st["sm2_interval"] == 1.0         # one review, not four (four would already be 16 days)
    assert st["due_at"] == t0 + int(days * config.MS_PER_DAY) and r["next_due_in_days"] <= days


def test_repair_moves_repeats_and_rebuilds_the_schedule(client, monkeypatch, tmp_path):
    from backend import repair_repeats
    h1, h2 = login(client, "p01", "pw-for-p01!"), login(client, "p02", "pw-for-p02!")
    c1, c2 = make_concepts(client, h1)[0]["concept_id"], make_concepts(client, h2)[0]["concept_id"]
    _set_arm(c1, "sm2"); _set_arm(c2, "sm2")
    pattern = [True, True, False, True, True, True, True, True, False, True, True]     # 11 taps, like the report: 4 questions cycling
    with monkeypatch.context() as m:                                # the old behaviour: no memory of the sitting
        m.setattr(main, "sitting_question_ids", lambda *a: [-1])          # never "already answered", and never "not due yet"
        for ok in pattern:
            answer(client, h1, c1, ok); client.clock["t"] += 10_000
    client.clock["t"] -= 10_000 * len(pattern)
    for i, ok in enumerate(pattern):                                 # the same taps with the fix: only the first pass is accepted
        if i < llm.N_PRACTICE:
            answer(client, h2, c2, ok)
        client.clock["t"] += 10_000
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM responses WHERE concept_id=?", (c1,)).fetchone()[0] == len(pattern)
        conn.execute("UPDATE state SET sm2_reps=11, sm2_interval=348, due_at=last_ts+348*? WHERE concept_id=?", (config.MS_PER_DAY, c1))   # what the old engine stored
        report = repair_repeats.repair(conn, main.get_models())
        rows = {r["user_id"]: dict(r) for r in conn.execute("SELECT * FROM state")}
        users = {r["user_id"]: (r["ability"], r["n_answers"]) for r in conn.execute("SELECT * FROM users")}
        kept = [tuple(r) for r in conn.execute("SELECT user_id, correct, pred_R, mastery_after, stability_after, mode FROM responses ORDER BY user_id, ts")]
        assert conn.execute("SELECT COUNT(*) FROM repeat_answers").fetchone()[0] == len(pattern) - llm.N_PRACTICE
    u1, u2 = rows[min(rows)], rows[max(rows)]
    for k in ("mastery", "n_sessions", "n_responses", "stability_days", "sm2_ef", "sm2_reps", "sm2_interval", "due_at"):
        assert u1[k] == pytest.approx(u2[k]), k                      # repaired account == an account that never saw the bug
    assert users[u1["user_id"]] == pytest.approx(users[u2["user_id"]])
    assert [r[1:] for r in kept if r[0] == u1["user_id"]] == [r[1:] for r in kept if r[0] == u2["user_id"]]
    assert sum(r["repeats_moved"] for r in report) == len(pattern) - llm.N_PRACTICE
    with db.session() as conn:                                       # running it again changes nothing
        assert sum(r["repeats_moved"] for r in repair_repeats.repair(conn, main.get_models())) == 0
        assert dict(conn.execute("SELECT * FROM state WHERE concept_id=?", (c1,)).fetchone()) == pytest.approx(u1)


def test_repair_replay_matches_the_live_api(client):
    """With no repeats, rebuilding from the answers gives back exactly what the API stored."""
    from backend import repair_repeats
    h = login(client, "p01", "pw-for-p01!")
    a, b = [c["concept_id"] for c in make_concepts(client, h)]
    _set_arm(b, "sm2")
    for day in range(3):
        for cid in (a, b):
            for ok in (True, False, True):
                answer(client, h, cid, ok); client.clock["t"] += 30_000
        client.clock["t"] += 2 * config.MS_PER_DAY
    with db.session() as conn:
        live = {r["concept_id"]: dict(r) for r in conn.execute("SELECT * FROM state")}
        logged = [tuple(r) for r in conn.execute("SELECT pred_R, elapsed_days, mode, was_due, stability_after, mastery_after FROM responses ORDER BY response_id")]
        user = tuple(conn.execute("SELECT ability, n_answers FROM users WHERE username='p01'").fetchone())
        repair_repeats.repair(conn, main.get_models())
        assert {r["concept_id"]: dict(r) for r in conn.execute("SELECT * FROM state")} == live
        assert [tuple(r) for r in conn.execute("SELECT pred_R, elapsed_days, mode, was_due, stability_after, mastery_after FROM responses ORDER BY response_id")] == logged
        assert tuple(conn.execute("SELECT ability, n_answers FROM users WHERE username='p01'").fetchone()) == user


def test_admin_phone_view(client):
    hs = login(client, "p01", "pw-for-p01!")
    with db.session() as conn:
        auth.create_user(conn, "boss", "boss-pass-12", "admin")
    ha = login(client, "boss", "boss-pass-12", consent=False)
    for path in ("/api/admin/overview", "/api/admin/person/1", "/api/admin/final-questions"):
        assert client.get(path, headers=hs).status_code == 403                                  # students never see it
    cs = make_concepts(client, hs)
    for c in cs:
        assert answer(client, hs, c["concept_id"], True).status_code == 200
    o = client.get("/api/admin/overview", headers=ha).json()
    people = {p["username"]: p for p in o["people"]}
    assert set(people) == {"p01", "p02", "demo", "boss"}                                        # every account, with its role
    p = people["p01"]
    assert p["name"] == "Test Person" and p["topics"] == ["Bio"] and p["answers"] == 2 and p["concepts"] == 2
    assert p["signed_up"] and p["last_7"][-1] is True and p["final"]["total"] > 0
    assert people["p02"]["status"] == "never" and not people["p02"]["signed_up"]
    assert o["today"]["students"] == 2 and o["today"]["started"] == 1 and o["final"]["eligible"] == 1
    assert {a["arm"] for a in o["experiment"]["arms"]} == {"remem", "sm2", "fixed"}
    d = client.get(f"/api/admin/person/{p['user_id']}", headers=ha).json()
    assert d["topic_list"][0]["concepts"] == 2 and sum(d["topic_list"][0]["arms"].values()) == 2 and len(d["days"]) == 14
    assert client.get("/api/admin/person/9999", headers=ha).status_code == 404
    q = client.get("/api/admin/final-questions", headers=ha).json()["people"]
    assert len(q) == 1 and q[0]["username"] == "p01" and len(q[0]["concepts"]) == 2
    assert all(0 <= x["correct"] < len(x["options"]) for c in q[0]["concepts"] for x in c["questions"])


def test_pilot_over_students_get_thanks_only(client, monkeypatch):
    """Once the pilot is over, real students get no questions or reminders; demo and owner accounts carry on."""
    hs = login(client, "p01", "pw-for-p01!")
    make_concepts(client, hs)
    hd = login(client, "demo", "demo-pass-1")
    monkeypatch.setattr(config, "PILOT_OVER", True)
    r = client.post("/api/auth/login", json={"username": "p01", "password": "pw-for-p01!"})
    assert r.status_code == 200 and r.json()["pilot_over"] is True
    h2 = {"Authorization": "Bearer " + r.json()["token"]}
    assert client.get("/api/auth/profile", headers=h2).json()["pilot_over"] is True
    for path in ("/api/due", "/api/concepts", "/api/topics", "/api/test/next", "/api/push/key"):
        assert client.get(path, headers=hs).status_code == 410, path
    assert client.post("/api/notes", json={"title": "x", "text": NOTE}, headers=hs).status_code == 410
    assert client.post("/api/respond", json={"question_id": 1, "chosen_index": 0, "idempotency_key": "k"}, headers=hs).status_code in (410, 422)
    assert client.post("/api/auth/logout", headers=hs).status_code == 200            # signing out still works
    r = client.post("/api/auth/login", json={"username": "demo", "password": "demo-pass-1"})
    assert r.json()["pilot_over"] is False
    assert client.get("/api/due", headers=hd).status_code == 200                       # demo accounts are not real users
    monkeypatch.setattr(config, "PILOT_OVER", False)                                   # the switch reopens the app for a re-presentation
    assert client.get("/api/due", headers=login(client, "p02", "pw-for-p02!")).status_code == 200


def test_thanks_names_from_file_then_from_profiles(client, tmp_path, monkeypatch):
    h = login(client, "p01", "pw-for-p01!")
    monkeypatch.setattr(config, "THANKS_FILE", tmp_path / "none.txt")
    assert client.get("/api/auth/thanks", headers=h).json()["names"] == []            # nobody has answered yet
    f = tmp_path / "thanks.txt"
    f.write_text("# comment\nHazel Ma'am | my guide\n\nBhameksh\n", encoding="utf-8")
    monkeypatch.setattr(config, "THANKS_FILE", f)
    assert client.get("/api/auth/thanks", headers=h).json()["names"] == [{"name": "Hazel Ma'am", "role": "my guide"}, {"name": "Bhameksh", "role": ""}]
    assert client.get("/api/auth/thanks").status_code == 401                            # signed-in people only
