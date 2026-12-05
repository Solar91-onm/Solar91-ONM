"""The sign-in panel offers exactly one way in: Continue with Google.

Replaces tests/test_code_signin.py, which pinned the Clerk e-mail-code flow that the Supabase
cut-over removed.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AUTH = (ROOT / "frontend/static/js/auth-gate.js").read_text(encoding="utf8")
INDEX = (ROOT / "frontend/templates/index.html").read_text(encoding="utf8")


def test_no_password_sign_in():
    assert "signInWithPassword" not in AUTH
    assert 'type="password"' not in AUTH


def test_google_oauth_is_the_sign_in_flow():
    assert "signInWithOAuth" in AUTH
    assert 'provider:"google"' in AUTH
    assert "redirectTo:window.location.origin" in AUTH
    assert "Continue with Google" in AUTH


def test_the_retired_clerk_code_flow_is_gone():
    for leftover in (
        "signIn.create", "prepareFirstFactor", "attemptFirstFactor",
        "prepareEmailAddressVerification", "attemptEmailAddressVerification",
        'autocomplete="one-time-code"', "S91_CODE_RESEND_SECONDS",
        "clerk-code", "window.Clerk",
    ):
        assert leftover not in AUTH, leftover


def test_the_button_is_big_enough_for_a_gloved_thumb():
    """Minimum 44px; this is pressed on a phone at a plant."""
    form = AUTH.split("function s91ShowGoogleSignIn(", 1)[1].split("\n}", 1)[0]
    assert "min-height:48px" in form
    assert "width:100%" in form


def test_sign_out_goes_through_supabase():
    assert "s91Supabase.auth.signOut()" in AUTH
    assert "async function s91SignOut()" in AUTH


def test_the_token_comes_from_the_live_session_not_a_held_copy():
    body = AUTH.split("async function s91AuthToken(fresh){", 1)[1].split("\n}", 1)[0]
    assert "s91Supabase.auth.getSession()" in body
    assert "refreshSession()" in body, "fresh=true must rotate the token"


def test_a_refreshed_token_is_picked_up_rather_than_a_stale_one():
    assert "onAuthStateChange" in AUTH


def test_the_oauth_callback_is_completed_and_the_url_tidied():
    ready = AUTH.split("async function s91AuthReady(){", 1)[1].split("\n}", 1)[0]
    assert "detectSessionInUrl:true" in ready
    assert "auth.getSession()" in ready
    assert "s91CleanAuthUrl()" in ready
    # A spent authorisation code must not survive a reload.
    clean = AUTH.split("function s91CleanAuthUrl(){", 1)[1].split("\n}", 1)[0]
    assert "searchParams.delete" in clean and "replaceState" in clean


def test_the_page_loads_supabase_js_and_publishes_only_public_config():
    assert "@supabase/supabase-js@2" in INDEX
    assert "clerk" not in INDEX.lower()
    assert "supabaseAnonKey" in INDEX
    assert "service_role" not in INDEX
    assert "supabase_service_role_key" not in INDEX


def test_invite_email_tells_people_to_press_continue_with_google():
    mailer = (ROOT / "app/notifications/mailer.py").read_text(encoding="utf8")
    assert "Continue with Google" in mailer
    assert "Sign up" not in mailer
    # The retired code flow must not still be promised to new people.
    assert "6-digit" not in mailer
    assert "Email me a sign-in code" not in mailer
