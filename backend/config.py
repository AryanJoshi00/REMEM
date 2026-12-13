"""Runtime configuration (env + constants). Secrets come only from the environment / .env."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

DB_PATH = Path(os.getenv("REMEM_DB", ROOT / "data" / "pilot" / "remem.db"))
ARTIFACTS = ROOT / "artifacts"
WEBAPP = ROOT / "webapp"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
# Models are tried in order; free-tier models are retired/overloaded without notice (spec 21.3), so keep a fallback list.
GEMINI_MODELS = [m.strip() for m in os.getenv("GEMINI_MODELS", "gemini-3.5-flash,gemini-3.1-flash-lite,gemini-flash-lite-latest").split(",") if m.strip()]
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "40"))
LLM_MIN_INTERVAL_S = float(os.getenv("LLM_MIN_INTERVAL_S", "4"))
PROMPT_VERSION = "v1"

THETA = float(os.getenv("REMEM_THETA", "0.85"))
T_MIN_DAYS = float(os.getenv("REMEM_T_MIN_DAYS", "1.0"))
T_MAX_DAYS = float(os.getenv("REMEM_T_MAX_DAYS", "180"))
FIXED_INTERVAL_DAYS = 3.0

MAX_STUDENT_ACCOUNTS = int(os.getenv("REMEM_MAX_STUDENTS", "15"))     # 10 for the study plus 5 spares; the best 10 are chosen for analysis
NOTES_PER_DAY = int(os.getenv("REMEM_NOTES_PER_DAY", "3"))
USE_FALLBACK_BANK = os.getenv("REMEM_FALLBACK", "1") == "1"       # ready-made topics fall back to the pre-written quiz when the language model fails
MAX_NOTE_CHARS = 6000
MAX_CHUNKS_PER_NOTE = 6
SESSION_TTL_HOURS = 24 * 7
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW_S = 600

# Population defaults used for brand-new notes concepts (taken from the EdNet training split; spec 9.7)
DEFAULT_ABILITY = 0.67
DEFAULT_DIFFICULTY = 0.33
MCQ_GUESS = 0.25            # four-option multiple choice
MS_PER_DAY = 86_400_000
SESSION_GAP_MS = 30 * 60 * 1000
ABILITY_GAMMA = 0.9
CONSENT_VERSION = "v2"

# The pilot is over: real students (role "student") see only a thank-you page, get no questions and no reminders.
# Demo, guide, tester and owner accounts are unaffected. Set REMEM_PILOT_OVER=0 to reopen everything (e.g. for a re-presentation).
PILOT_OVER = os.getenv("REMEM_PILOT_OVER", "1") == "1"
THANKS_FILE = Path(os.getenv("REMEM_THANKS_FILE", ROOT / "data" / "pilot" / "thanks.txt"))   # names on the thank-you page, one per line; never committed

# Review reminders (web push). Off until both keys are set; make them once with `python -m backend.push keys`.
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "")
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", "")                     # the site address (https://...), so push services know who sends
REMINDERS_ON = os.getenv("REMEM_REMINDERS", "1") == "1"
REMIND_EVERY_S = int(os.getenv("REMEM_REMIND_EVERY_S", "900"))     # how often the server looks for concepts that have fallen due
NUDGES_ON = os.getenv("REMEM_NUDGES", "1") == "1"                    # playful reminder copy (0 = the plain wording)
REMIND_FROM_HOUR, REMIND_UNTIL_HOUR = 9, 21                         # reminders only go out between 9 am and 9 pm India time
TZ_OFFSET_MS = int(5.5 * 3600 * 1000)                              # India Standard Time, UTC+5:30
