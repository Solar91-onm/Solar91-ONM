"""Sign-in gate regression tests.

The access panel lives in ``frontend/static/js/auth-gate.js``. These tests pin the behaviour
that must not drift across the Clerk -> Supabase cut-over: the single token retry before
sign-out, readable API error messages, and the Continue-with-Google button.

Tests that asserted on the retired frontend bundle were removed with it; the new frontend is
covered by tests/test_portal_frontend.py.
"""
from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _node(script, timeout=30):
    run = subprocess.run(['node', '-e', script], cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    assert run.returncode == 0, run.stdout + run.stderr


def test_expired_token_401_is_retried_once_with_a_fresh_token_before_sign_out():
    script=textwrap.dedent(r'''
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const s=fs.readFileSync('frontend/static/js/auth-gate.js','utf8');
      const start=s.indexOf('async function apiFetch(');assert(start>=0);
      let i=s.indexOf('{',start),depth=0,end=-1;
      for(let j=i;j<s.length;j++){if(s[j]==='{')depth++;else if(s[j]==='}'&&--depth===0){end=j+1;break}}
      assert(end>0);
      const run=async(statuses,read)=>{
        const auth=[];let signedOut=0,signIn=0;
        // apiFetch reads these from the surrounding file; the sandbox supplies them so the
        // slice under test can run on its own.
        const sandbox={AbortController,FormData,clearTimeout,setTimeout,
          s91AuthToken:async fresh=>fresh?'fresh':'stale',
          s91SessionRefresh:null,
          s91SessionReady:async()=>true,
          s91Supabase:{auth:{signOut:async()=>{signedOut++}}},
          s91ShowSignIn:()=>{signIn++},
          window:{},   // apiFetch reads window.Solar91Perf / window.Solar91Drafts
          fetch:async(_url,o)=>{auth.push(o.headers.Authorization);const status=statuses[auth.length-1];
            return {status,ok:status<400,headers:{get:()=>null},json:async()=>({saved:true})}}};
        vm.createContext(sandbox);vm.runInContext(s.slice(start,end),sandbox);
        let result,error;
        const opts=read?{}:{method:'POST',body:{a:1}};
        try{result=await sandbox.apiFetch('/api/pm-plan/import',opts)}catch(e){error=e}
        return {auth,signedOut,signIn,result,error};
      };
      (async()=>{
        // A write whose token expired on the way: one retry with a fresh token, then it saves.
        const ok=await run([401,200]);
        assert.deepStrictEqual(ok.auth,['Bearer stale','Bearer fresh']);
        assert.strictEqual(ok.signedOut,0);assert.strictEqual(ok.result.saved,true);

        // Genuinely signed out: still only one retry, then sign out and show the panel.
        const bad=await run([401,401]);
        assert.strictEqual(bad.auth.length,2,'only one retry');
        assert.strictEqual(bad.signedOut,1);assert.strictEqual(bad.signIn,1);
        // A failed write must say it was NOT saved and that the typed entry is kept.
        assert(/was not saved/.test(bad.error.message),bad.error.message);
        assert(/still be here/.test(bad.error.message),bad.error.message);

        // A read says "Authentication required" -- the string assets/js/app.js matches on to
        // redraw the sign-in panel.
        const readBad=await run([401,401],true);
        assert.strictEqual(readBad.auth.length,2,'only one retry');
        assert.strictEqual(readBad.signedOut,1);assert.strictEqual(readBad.signIn,1);
        assert.strictEqual(readBad.error.message,'Authentication required');
      })().catch(error=>{console.error(error);process.exitCode=1});
    ''')
    _node(script)


def test_api_errors_read_as_sentences_not_bare_http_codes():
    """FastAPI validation lists and proxy error pages must not reach people as "HTTP 422" / "HTTP 502"."""
    script=textwrap.dedent(r'''
      const fs=require('fs'),vm=require('vm'),assert=require('assert');
      const s=fs.readFileSync('frontend/static/js/auth-gate.js','utf8');
      const a=s.indexOf('const S91_HTTP_MESSAGES='),b=s.indexOf('async function apiFetch(');
      assert(a>0&&b>a);
      const box={};vm.createContext(box);vm.runInContext(s.slice(a,b)+';this.msg=s91ApiErrorMessage',box);
      assert.strictEqual(box.msg(409,{detail:'Ticket is already closed'}),'Ticket is already closed');
      const v=box.msg(422,{error:'validation_error',detail:[{loc:['body','etc_at'],msg:'Input should be a valid datetime'},{loc:['body','severity'],msg:'Value error, severity must be Critical or Medium'}]});
      assert.strictEqual(v,'Please check: Etc at: Input should be a valid datetime; Severity: severity must be Critical or Medium');
      assert(!/HTTP/.test(box.msg(502,{})),'proxy error page');
      assert(/waking up/.test(box.msg(503,null)));
      assert.strictEqual(box.msg(400,{detail:{message:'Bad file'}}),'Bad file');
      assert(/HTTP 418/.test(box.msg(418,{})));
    ''')
    _node(script)


GOOGLE_FORM_HARNESS = r"""
  const fs=require('fs'),vm=require('vm'),assert=require('assert');
  const s=fs.readFileSync('frontend/static/js/auth-gate.js','utf8');
  const a=s.indexOf('/* ---- Google sign-in ----'),b=s.indexOf('/* ---- sign-in page life');
  assert(a>0&&b>a);
  // A minimal page: the sign-in form's elements, and a fake Supabase client the scenario controls.
  function page(signInWithOAuth){
    const els={},calls={oauth:[],woke:0},handlers={};
    const el=id=>els[id]||(els[id]={id,value:'',textContent:'',innerHTML:'',style:{},disabled:false,
      addEventListener(type,fn){handlers[id+':'+type]=fn}});
    const glow={innerHTML:''};
    const sandbox={setTimeout,clearTimeout,console,esc:v=>String(v==null?'':v),
      s91RedirectError:'',   // declared above this slice, with the URL-cleaning helpers
      fetch:async()=>{calls.woke++;return {}},
      s91Supabase:{auth:{signInWithOAuth:async o=>{calls.oauth.push(o);return signInWithOAuth(o);}}},
      document:{querySelector:sel=>sel==='.s91-glow'?glow:null,getElementById:el,body:{contains:()=>true}},
      window:{location:{origin:'https://solar91-onm.onrender.com'}}};
    vm.createContext(sandbox);
    vm.runInContext(s.slice(a,b)+';s91ShowGoogleSignIn("")',sandbox);
    return {els,calls,glow,submit:()=>handlers['s91-signin-form:submit']({preventDefault(){}})};
  }
"""


def _run_node(body):
    _node(GOOGLE_FORM_HARNESS + "(async()=>{" + body + "})().catch(e=>{console.error(e);process.exitCode=1});")


def test_the_panel_offers_one_full_width_google_button_and_nothing_to_type():
    _run_node(r"""
      const p=page(async()=>({error:null}));
      assert(/Continue with Google/.test(p.glow.innerHTML),'button label');
      assert(/min-height:48px/.test(p.glow.innerHTML),'at least 44px tall for phone use');
      assert(/width:100%/.test(p.glow.innerHTML),'full width');
      assert(/<svg/.test(p.glow.innerHTML),'Google mark');
      assert(!/one-time-code|type="email"|Resend code/.test(p.glow.innerHTML),'nothing left to type');
    """)


def test_pressing_the_button_starts_google_at_this_origin():
    _run_node(r"""
      const p=page(async()=>({error:null}));
      await p.submit();
      assert.strictEqual(JSON.stringify(p.calls.oauth),
        JSON.stringify([{provider:'google',options:{redirectTo:'https://solar91-onm.onrender.com'}}]));
      assert.strictEqual(p.calls.woke,1,'the sleeping server is woken during the Google round trip');
      assert.strictEqual(p.els['s91-google'].disabled,true,'stays disabled while the browser navigates');
    """)


def test_a_double_tap_starts_exactly_one_redirect():
    _run_node(r"""
      const p=page(async()=>({error:null}));
      await Promise.all([p.submit(),p.submit()]);
      assert.strictEqual(p.calls.oauth.length,1,'one redirect only, got '+p.calls.oauth.length);
    """)


def test_a_failed_start_is_readable_and_the_button_works_again():
    _run_node(r"""
      const net=page(async()=>({error:new Error('TypeError: Failed to fetch')}));
      await net.submit();
      assert.strictEqual(net.els['s91-google'].disabled,false,'usable again');
      assert.strictEqual(net.els['s91-google-label'].textContent,'Continue with Google');
      assert(/internet connection/.test(net.els['s91-signin-error'].innerHTML),
             net.els['s91-signin-error'].innerHTML);
      // No raw URLs or stack text in front of the person.
      assert(!/https?:\/\//.test(net.els['s91-signin-error'].innerHTML));
    """)


REDIRECT_HARNESS = r"""
  const fs=require('fs'),vm=require('vm'),assert=require('assert');
  const s=fs.readFileSync('frontend/static/js/auth-gate.js','utf8');
  const a=s.indexOf('let s91RedirectError='),b=s.indexOf('/* ---- sign-in page life');
  assert(a>0&&b>a);
  const slice=s.slice(a,b);
  // Land on `url` as if Google had just redirected back, then draw the panel.
  function arriveAt(url){
    const els={},handlers={},glow={innerHTML:''};
    const el=id=>els[id]||(els[id]={id,value:'',textContent:'',innerHTML:'',style:{},disabled:false,
      addEventListener(t,fn){handlers[id+':'+t]=fn}});
    let replaced=null;
    const sandbox={setTimeout,clearTimeout,console,esc:v=>String(v==null?'':v),URL,
      fetch:async()=>({}),
      s91Supabase:{auth:{signInWithOAuth:async()=>({error:null})}},
      document:{title:'t',querySelector:sel=>sel==='.s91-glow'?glow:null,getElementById:el,body:{contains:()=>true}},
      window:{location:{href:url,origin:'https://solar91-onm.onrender.com'},
              history:{replaceState:(a,b,u)=>{replaced=u}}}};
    vm.createContext(sandbox);
    vm.runInContext(slice+';s91CleanAuthUrl();s91ShowGoogleSignIn("")',sandbox);
    return {err:(els['s91-signin-error']&&els['s91-signin-error'].innerHTML)||'',replaced};
  }
"""


def _run_redirect(body):
    _node(REDIRECT_HARNESS + "(()=>{" + body + "})();")


def test_a_cancelled_google_sign_in_explains_itself():
    """Otherwise pressing Cancel at Google returns to an unexplained sign-in screen."""
    _run_redirect(r"""
      const r=arriveAt('https://solar91-onm.onrender.com/?error=access_denied&error_description=The+user+denied+the+request');
      assert(/cancelled/i.test(r.err),r.err);
      assert.strictEqual(r.replaced,'/','the redirect parameters are stripped');
    """)


def test_a_misconfigured_oauth_client_names_who_can_fix_it():
    _run_redirect(r"""
      const r=arriveAt('https://solar91-onm.onrender.com/?error=redirect_uri_mismatch');
      assert(/sign-in settings need checking/.test(r.err),r.err);
    """)


def test_a_spent_authorisation_code_is_not_left_in_the_url():
    """A reload must not be able to replay it."""
    _run_redirect(r"""
      const ok=arriveAt('https://solar91-onm.onrender.com/?code=abc123&state=xyz');
      assert.strictEqual(ok.replaced,'/','code and state removed');
      assert.strictEqual(ok.err,'','a successful callback shows no error');
      // Parameters that are not part of the OAuth round trip survive.
      const kept=arriveAt('https://solar91-onm.onrender.com/?signin=1&code=abc');
      assert.strictEqual(kept.replaced,'/?signin=1');
      // An ordinary visit rewrites nothing.
      const plain=arriveAt('https://solar91-onm.onrender.com/');
      assert.strictEqual(plain.replaced,null);
      assert.strictEqual(plain.err,'');
    """)


def test_signing_in_brings_the_portal_shell_back_without_a_refresh():
    """The sign-in panel draws into #app, where the portal shell lives. The shell must be set aside,
    not destroyed, and put back before the portal renders, or sign-in leaves the person on the
    sign-in screen until a refresh."""
    gate = (ROOT / "frontend/static/js/auth-gate.js").read_text(encoding="utf-8")
    app = (ROOT / "assets/js/app.js").read_text(encoding="utf-8")
    # both screens that draw into #app set the shell aside first
    assert gate.count("s91SetAsideShell();\n  document.getElementById(\"app\").innerHTML") == 2
    assert "app.replaceChildren(...S91_SHELL_NODES)" in gate
    restore = app.index("global.s91RestoreShell()")
    assert restore < app.index("renderPortal({ name: AUTH_IDENTITY.name")


def test_the_two_access_refusals_send_people_to_different_help():
    """403 "not registered" is for the O&M Head to fix; 403 "disabled" means access was removed.
    They must not collapse into one generic failure, and both must leave no half-signed-in app."""
    app = (ROOT / "assets/js/app.js").read_text(encoding="utf-8")
    catch = app.split("} catch (e) {", 1)[1]

    not_registered = catch.index("not registered for Solar91")
    disabled = catch.index("account is disabled")
    assert not_registered < disabled, "both branches present, before the generic card"

    unregistered_branch = catch[not_registered:disabled]
    assert "s91SignedInEmail()" in unregistered_branch, "the refused address is named"
    assert "Ask your O&M Head to add" in unregistered_branch
    assert "s91DropSession()" in unregistered_branch

    disabled_branch = catch[disabled:catch.index("Solar91 could not start")]
    assert "Your Solar91 access has been removed" in disabled_branch
    assert "s91DropSession()" in disabled_branch, "signed out, not left half-logged-in"
