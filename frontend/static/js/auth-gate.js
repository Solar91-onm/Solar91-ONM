/* ============================================================================
   auth-gate.js — Solar91 sign-in gate.

   Sign-in is Supabase Auth with Google. The branded login panel, token
   handling and the API fetch wrapper behave as they did under Clerk; only the
   identity provider and the form inside the panel changed. Supabase refreshes
   access tokens by itself, so every request reads the token from the live
   session rather than holding one.

   Do not restyle or re-order this file: it is the access panel.
   ============================================================================ */



"use strict";

const AUTH_PROVIDER = (window.S91_CONFIG && window.S91_CONFIG.authProvider) || "supabase";
const AUTH_IDENTITY={name:null,role:null};

/* The portal shell (sidebar, header, pages) lives inside #app, the same element the sign-in panel and these cards draw
   into. Set the shell's nodes aside the first time either is drawn and put them back before the portal starts:
   otherwise a completed sign-in had no portal left to show and only a page refresh brought it back. */
let S91_SHELL_NODES=null;
function s91SetAsideShell(){
  const app=document.getElementById("app");
  if(S91_SHELL_NODES===null&&app&&app.querySelector(".ep-shell"))S91_SHELL_NODES=Array.from(app.childNodes);
}
function s91RestoreShell(){
  const app=document.getElementById("app");
  if(!app||app.querySelector(".ep-shell")||!S91_SHELL_NODES)return;
  app.replaceChildren(...S91_SHELL_NODES);
}

function authSetupCard(title, detail){
  s91SetAsideShell();
  document.getElementById("app").innerHTML = '<div style="min-height:100vh;display:grid;place-items:center;padding:24px;background:#F4F6F5;font-family:Inter,system-ui,sans-serif"><div style="width:min(520px,100%);background:#fff;border:1px solid #E4E9E6;border-radius:16px;padding:24px;box-shadow:0 12px 38px rgba(16,24,20,.10)"><div style="display:flex;align-items:center;gap:10px"><img src="/static/brand/solar91-emblem.png" height="34" alt=""><img src="/static/brand/solar91-wordmark.png" height="22" alt="SOLAR 91"></div><h2 style="margin:8px 0 8px;font-size:22px">'+title+'</h2><p style="margin:0;color:#4F5B55;line-height:1.55">'+detail+'</p></div></div>';
}
/* ---- Supabase client ----------------------------------------------------------
   One client for the page. It persists the session in localStorage, refreshes the
   access token on its own, and — because detectSessionInUrl is on — completes the
   Google redirect by exchanging the code in the URL for a session. */
let s91Supabase=null;
let s91AuthStateBound=false;

async function s91AuthReady(){
  if(s91Supabase)return true;
  const url=window.S91_CONFIG?.supabaseUrl,key=window.S91_CONFIG?.supabaseAnonKey;
  if(AUTH_PROVIDER!=="supabase"||!url||!key){
    authSetupCard("Authentication setup required","Sign-in is unavailable. Configure SUPABASE_URL, SUPABASE_ANON_KEY and SUPABASE_JWT_ISSUER on the server, then reload.");
    return false;
  }
  const deadline=Date.now()+10000;
  while(!window.supabase?.createClient&&Date.now()<deadline)await new Promise(resolve=>setTimeout(resolve,100));
  if(!window.supabase?.createClient){
    authSetupCard("Authentication setup required","The sign-in service could not be loaded. Check your connection and reload.");
    return false;
  }
  s91Supabase=window.supabase.createClient(url,key,{
    auth:{persistSession:true,autoRefreshToken:true,detectSessionInUrl:true,flowType:"pkce"}
  });
  /* A refreshed token must never be missed: every request reads getSession(), and this keeps
     the portal's own state in step when Supabase rotates the token or the session ends. */
  if(!s91AuthStateBound){
    s91AuthStateBound=true;
    s91Supabase.auth.onAuthStateChange((event)=>{
      if(event==="SIGNED_OUT"){s91ClearInflight();}
    });
  }
  /* Completing the Google redirect leaves ?code=... (or an error) in the address bar.
     Read the session first, then tidy the URL so a reload cannot replay a spent code. */
  try{await s91Supabase.auth.getSession();}catch(e){ /* reported by the caller */ }
  s91CleanAuthUrl();
  return true;
}

/* An error Google sent back on the redirect (the person pressed Cancel, or the OAuth client is
   misconfigured). Kept here because the URL is tidied before the panel is drawn; without it a
   cancelled sign-in would silently return to an unexplained sign-in screen. */
let s91RedirectError="";

/** Remove the OAuth redirect parameters, keeping the rest of the URL intact. */
function s91CleanAuthUrl(){
  try{
    const here=new URL(window.location.href);
    let touched=false;
    const code=here.searchParams.get("error"),detail=here.searchParams.get("error_description");
    if(code||detail)s91RedirectError=s91RedirectMessage(code,detail);
    for(const key of ["code","error","error_description","error_code","state"]){
      if(here.searchParams.has(key)){here.searchParams.delete(key);touched=true;}
    }
    if(here.hash&&/access_token=|error=/.test(here.hash)){here.hash="";touched=true;}
    if(touched)window.history.replaceState({},document.title,here.pathname+(here.search||"")+(here.hash||""));
  }catch(e){ /* older browser: leaving the URL alone is harmless */ }
}

/** Plain words for what Google sent back. */
function s91RedirectMessage(code,detail){
  const text=String(code||"")+" "+String(detail||"");
  if(/access_denied|cancell?ed/i.test(text))return "Sign-in was cancelled. Press Continue with Google to try again.";
  if(/redirect_uri|invalid_client|unauthorized_client/i.test(text))
    return "Google refused the sign-in request. Tell your O&M Head the portal's sign-in settings need checking.";
  return "Google could not complete the sign-in. Press Continue with Google to try again.";
}

/** The Google address of the current session, for error messages that must name it. */
async function s91SignedInEmail(){
  try{
    const {data}=await s91Supabase.auth.getSession();
    return data?.session?.user?.email||"";
  }catch(e){return "";}
}

/** Drop the session without leaving the page, for when the sign-in panel is about to be shown.

    A function, not the client itself: `s91Supabase` is a top-level `let`, so it is reachable as
    a bare identifier from the portal's other scripts but never as `window.s91Supabase`. */
async function s91DropSession(){
  try{
    if(typeof s91ClearInflight==="function")s91ClearInflight();
    if(s91Supabase)await s91Supabase.auth.signOut();
  }catch(e){ /* already signed out, or offline: the local session is cleared either way */ }
}

/** True when a Supabase session exists right now. */
async function s91HasSession(){
  try{
    const {data}=await s91Supabase.auth.getSession();
    return !!data?.session;
  }catch(e){return false;}
}

function s91ShowSignIn(errorMessage){
  const h=new Date().getHours();
  const greet=h<12?"Good morning":h<17?"Good afternoon":"Good evening";
  const EM='<img src="/static/brand/solar91-emblem.png" alt="">';
  const panels=Array.from({length:36},(_,i)=>'<div class="s91-pv" style="--d:'+((i%9)*0.25+Math.floor(i/9)*0.5)+'s"></div>').join("");
  s91SetAsideShell();
  document.getElementById("app").innerHTML=
   '<div class="s91-auth">'+
    '<aside class="s91-hero" aria-hidden="true">'+
      '<div class="s91-tone"></div>'+
      '<canvas class="s91-mesh"></canvas>'+
      '<div class="s91-mark91">91</div>'+
      '<div class="s91-sun"><i class="rip"></i><i class="rip"></i><i class="rip"></i><i class="rays"></i><i class="core">'+EM+'</i></div>'+
      '<div class="s91-cloud c1"></div><div class="s91-cloud c2"></div><div class="s91-cloud c3"></div>'+
      '<div class="s91-float f1">'+EM+'</div><div class="s91-float f2">'+EM+'</div><div class="s91-float f3">'+EM+'</div><div class="s91-float f4">'+EM+'</div>'+
      '<div class="s91-copy">'+
        '<div class="s91-hbrand">'+EM+'<img class="w" src="/static/brand/solar91-wordmark.png" alt="SOLAR 91"><small>Energizing India</small></div>'+
        '<span class="s91-pill">☀️ '+greet+', team!</span>'+
        '<h1>Powering India,<br><em>one sunrise</em> at a time.</h1>'+
        '<p>Every plant, every issue, every scheduled visit — together in one bright place.</p>'+
      '</div>'+
      '<div class="s91-chips">'+
        '<div class="s91-chip s91-ai"><span class="dot"></span><span class="lbl">Solar91 AI</span><span class="typed" id="s91-typed"></span><span class="caret"></span></div>'+
        '<div class="s91-chip s91-curve"><svg viewBox="0 0 200 60" width="200" height="60"><defs><linearGradient id="s91g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#16A34A" stop-opacity=".45"/><stop offset="1" stop-color="#16A34A" stop-opacity="0"/></linearGradient></defs><path class="area" d="M0 54 C40 54 60 6 100 6 S160 54 200 54 V60 H0Z" fill="url(#s91g)"/><path class="line" d="M0 54 C40 54 60 6 100 6 S160 54 200 54" fill="none" stroke="#16A34A" stroke-width="3" stroke-linecap="round"/></svg><div class="cap"><i class="blip"></i>Generation curve · always on</div><i class="orb"></i></div>'+
        '<div class="s91-chip"><i>✨</i>Panels sparkling</div>'+
      '</div>'+
      '<svg class="s91-hills" viewBox="0 0 800 300" preserveAspectRatio="none"><path d="M0 170 Q160 90 340 150 T800 120 V300 H0Z" fill="#5CB97A" opacity=".85"/><path d="M0 220 Q220 150 430 205 T800 180 V300 H0Z" fill="#2E9B5A"/></svg>'+
      '<div class="s91-field"><div class="s91-grid">'+panels+'</div></div>'+
      '<div class="s91-ticker"><div class="s91-track">'+Array(8).join('<span>SOLAR 91 &nbsp;✦&nbsp; ENERGIZING INDIA &nbsp;✦&nbsp; </span>')+'</div></div>'+
    '</aside>'+
    '<main class="s91-side"><i class="blob b1"></i><i class="blob b2"></i><i class="blob b3"></i>'+
      '<div class="s91-col">'+
        '<div class="s91-brand">'+EM.replace('<img','<img class="em"')+'<img class="wm" src="/static/brand/solar91-wordmark.png" alt="SOLAR 91"></div>'+
        '<h2 class="s91-title">O&amp;M Plant Operations</h2>'+
        '<p class="s91-sub">Sign in with the email your O&amp;M Head added</p>'+
        '<div class="s91-glow"></div>'+
        '<div class="s91-foot">Solar91 Cleantech Limited · <b>Energizing India</b></div>'+
      '</div>'+
    '</main>'+
   '</div>';
  s91ShowGoogleSignIn(errorMessage);
  s91Alive(document.querySelector(".s91-mesh"));
}

/* ---- Google sign-in ----
   One button: Supabase redirects to Google, Google comes back to this origin, and
   s91AuthReady() turns the code in the URL into a session. There is nothing to type,
   so there is no email field, no code field and no resend cooldown. */

/* Render's free plan sleeps the server after about 15 idle minutes. The Google round trip
   talks only to Supabase and Google, so the first request to this server lands after the
   redirect returns. Waking it while the person is choosing their Google account keeps that
   request off a cold start. Sends no data and no token. */
function s91WakeServer(){try{fetch("/health/ready",{cache:"no-store",credentials:"omit"}).catch(()=>{})}catch(_){}}

/** A readable message for a failed sign-in attempt. */
function s91SignInError(err){
  const m=String(err&&(err.message||err.error_description||err.error)||err||"");
  if(/popup|redirect_uri|invalid request/i.test(m))return "Google refused the sign-in request. Tell your O&M Head the portal's sign-in settings need checking.";
  if(/network|failed to fetch|load failed|networkerror/i.test(m))return "Could not reach the sign-in service. Check your internet connection and press the button again.";
  if(/rate|too many/i.test(m))return "Too many sign-in attempts. Wait a minute and try again.";
  return m||"Sign-in could not be started. Please try again.";
}

function s91ShowGoogleSignIn(errorMessage){
  const box=document.querySelector(".s91-glow");
  if(!box)return;
  /* 44px minimum height: this is tapped on a phone at a plant, often with gloves. */
  const btn="display:flex;align-items:center;justify-content:center;gap:10px;width:100%;min-height:48px;"+
            "padding:13px 16px;border:1px solid #D7DFD9;border-radius:10px;background:#fff;color:#1F2A24;"+
            "font-size:15px;font-weight:700;cursor:pointer;-webkit-tap-highlight-color:transparent";
  const G='<svg width="20" height="20" viewBox="0 0 48 48" aria-hidden="true" focusable="false">'+
    '<path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/>'+
    '<path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/>'+
    '<path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/>'+
    '<path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/>'+
    '</svg>';
  box.innerHTML=
    '<form id="s91-signin-form" style="display:grid;gap:12px;background:#fff;padding:20px;border:1px solid #E4E9E6;border-radius:14px">'+
      '<button id="s91-google" type="submit" style="'+btn+'">'+G+'<span id="s91-google-label">Continue with Google</span></button>'+
      '<p id="s91-signin-msg" role="status" style="margin:0;color:#2B4033;font-size:12px"></p>'+
      '<p id="s91-signin-error" role="alert" style="margin:0;color:#B42318;font-size:12.5px;line-height:1.5"></p>'+
      '<p style="margin:0;color:#6B7F72;font-size:11.5px;line-height:1.5">Use the Google account whose address your O&amp;M Head added. A different address will not have access.</p>'+
    '</form>';
  const $=id=>document.getElementById(id);
  const msg=t=>{const el=$("s91-signin-msg");if(el)el.textContent=t||""};
  const fail=t=>{const el=$("s91-signin-error");if(el)el.innerHTML=t||""};
  let busy=false;
  $("s91-signin-form").addEventListener("submit",async function(ev){
    ev.preventDefault();
    if(busy)return;                       // double tap or Enter twice: one redirect only
    busy=true;
    const button=$("s91-google"),label=$("s91-google-label");
    fail("");button.disabled=true;if(label)label.textContent="Opening Google…";
    msg("Taking you to Google to choose your account.");
    s91WakeServer();
    try{
      const {error}=await s91Supabase.auth.signInWithOAuth({
        provider:"google",
        options:{redirectTo:window.location.origin}
      });
      if(error)throw error;
      // The browser is navigating to Google now; leave the button disabled.
    }catch(err){
      busy=false;
      button.disabled=false;if(label)label.textContent="Continue with Google";
      msg("");fail(esc(s91SignInError(err)));
    }
  });
  // A cancelled or refused Google redirect explains itself here, unless the caller already
  // has something more specific to say (an access refusal from the server, say).
  const shown=errorMessage||s91RedirectError;
  s91RedirectError="";
  if(shown)fail(shown);
}

/* ---- sign-in page life: neural mesh + typing AI line. Both stop by themselves once the page is replaced. ---- */
function s91Alive(canvas){
  const still=window.matchMedia&&matchMedia("(prefers-reduced-motion: reduce)").matches;
  /* 1. typing "AI" status line */
  const el=document.getElementById("s91-typed");
  const msgs=["Scanning plant health…","Scheduling today’s O&M visits…","Predicting the next module cleaning…","Prioritising open site issues…","Syncing every site team…"];
  let mi=0,ci=0,del=false;
  (function type(){
    if(!el||!document.body.contains(el)) return;
    const m=msgs[mi];
    if(still){el.textContent=m;return;}
    ci+=del?-1:1; el.textContent=m.slice(0,ci);
    let wait=del?22:48;
    if(!del&&ci===m.length){del=true;wait=1700;}
    else if(del&&ci===0){del=false;mi=(mi+1)%msgs.length;wait=350;}
    setTimeout(type,wait);
  })();
  /* 2. glowing neural mesh with travelling data packets */
  if(!canvas||!canvas.getContext) return;
  const ctx=canvas.getContext("2d"),dpr=Math.min(window.devicePixelRatio||1,2),LINK=120;
  let w=0,h=0,pts=[];
  function size(){
    const r=canvas.getBoundingClientRect(); w=r.width; h=r.height;
    canvas.width=w*dpr; canvas.height=h*dpr; ctx.setTransform(dpr,0,0,dpr,0,0);
    const n=Math.round(Math.min(70,Math.max(22,w*h/14000)));
    pts=Array.from({length:n},()=>({x:Math.random()*w,y:Math.random()*h*0.72,vx:(Math.random()-.5)*.28,vy:(Math.random()-.5)*.28,p:Math.random()*6.28}));
  }
  size(); window.addEventListener("resize",size);
  function frame(t){
    if(!document.body.contains(canvas)){window.removeEventListener("resize",size);return;}
    if(document.hidden){requestAnimationFrame(frame);return;}
    ctx.clearRect(0,0,w,h);
    for(const p of pts){
      p.x+=p.vx; p.y+=p.vy;
      if(p.x<0||p.x>w)p.vx*=-1;
      if(p.y<0||p.y>h*.72)p.vy*=-1;
    }
    for(let i=0;i<pts.length;i++){
      for(let j=i+1;j<pts.length;j++){
        const a=pts[i],b=pts[j],dx=a.x-b.x,dy=a.y-b.y,d=Math.sqrt(dx*dx+dy*dy);
        if(d<LINK){
          ctx.strokeStyle="rgba(255,255,255,"+((1-d/LINK)*.55)+")"; ctx.lineWidth=1;
          ctx.beginPath(); ctx.moveTo(a.x,a.y); ctx.lineTo(b.x,b.y); ctx.stroke();
          if((i+j)%6===0){                       /* a golden "data packet" riding the link */
            const f=((t/1600)+i*.17)%1,px=a.x+(b.x-a.x)*f,py=a.y+(b.y-a.y)*f;
            ctx.fillStyle="rgba(255,196,40,.95)"; ctx.shadowColor="rgba(255,196,40,.9)"; ctx.shadowBlur=10;
            ctx.beginPath(); ctx.arc(px,py,2.2,0,6.283); ctx.fill(); ctx.shadowBlur=0;
          }
        }
      }
    }
    for(const p of pts){
      const r=1.8+Math.sin(t/650+p.p)*.7;
      ctx.fillStyle="rgba(255,255,255,.95)"; ctx.shadowColor="rgba(255,255,255,.95)"; ctx.shadowBlur=12;
      ctx.beginPath(); ctx.arc(p.x,p.y,r,0,6.283); ctx.fill(); ctx.shadowBlur=0;
    }
    if(!still) requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
}




/** The current Supabase access token, or null when there is no session.

    getSession() returns the live token and renews it by itself when it is close to expiry, so
    a stale token is never sent. `fresh` forces a rotation, which is what the 401 retry wants. */
async function s91AuthToken(fresh){
  if (AUTH_PROVIDER !== "supabase" || !s91Supabase) return null;
  try {
    if (fresh) {
      const {data,error}=await s91Supabase.auth.refreshSession();
      if (!error && data?.session?.access_token) return data.session.access_token;
    }
    const {data}=await s91Supabase.auth.getSession();
    return data?.session?.access_token || null;
  } catch (err) {
    console.warn("Sign-in session could not be read.");
  }
  return null;
}
/* Signing out must leave no unsaved text behind on a shared phone, whether or not drafts.js
   was ever fetched -- it ships with the three pages that own a long form, so a user who never
   opened one does not have it loaded. The sweep is the same prefix the module writes under. */
function s91ClearDrafts(){
  try{
    const store=window.sessionStorage;
    Object.keys(store).filter(key=>key.indexOf("solar91.draft.")===0).forEach(key=>store.removeItem(key));
  }catch(e){ /* storage blocked or unavailable: nothing was stored either */ }
}

async function s91SignOut(){
  try {
    if (typeof s91ClearInflight === "function") s91ClearInflight();
    s91ClearDrafts();
    if (s91Supabase) await s91Supabase.auth.signOut();
  } catch (e) {
    /* Already signed out, or the network is down. The redirect below still leaves the
       portal, and the local session was cleared either way. */
  } finally {
    window.location.assign("/");
  }
}

/* ── Coming back from the background ────────────────────────────────────────
   A phone that goes in a pocket has its webview frozen by the OS, and the token-refresh
   timer stops with it. The token is then stale the moment the engineer taps Save, and the
   recovery used to happen inside the failing request — at the worst possible time.

   Refreshing on resume instead moves that work to a point where nothing is at stake. By the
   time anything is saved the token is already current, so the common case never reaches the
   401 path at all. */

/** Resolve once there is a live session again, or false if there is not within `ms`. */
function s91SessionReady(ms){
  const deadline=Date.now()+(ms||4000);
  return new Promise(resolve=>{
    (async function poll(){
      if(s91Supabase&&await s91HasSession())return resolve(true);
      if(Date.now()>=deadline)return resolve(false);
      setTimeout(poll,120);
    }());
  });
}

/** One refresh at a time; requests started meanwhile await the same promise. */
let s91SessionRefresh=null;
function s91RefreshSession(){
  if(AUTH_PROVIDER!=="supabase"||!s91Supabase)return Promise.resolve();
  if(s91SessionRefresh)return s91SessionRefresh;
  s91SessionRefresh=(async()=>{
    try{ if(await s91SessionReady(4000)) await s91AuthToken(true); }
    catch(e){ /* the request path still has its own retry */ }
  })().finally(()=>{s91SessionRefresh=null;});
  return s91SessionRefresh;
}
if(typeof document!=='undefined'&&typeof document.addEventListener==='function'){
  document.addEventListener('visibilitychange',()=>{
    if(document.visibilityState==='visible')s91RefreshSession();
  });
  window.addEventListener('pageshow',event=>{ if(event&&event.persisted)s91RefreshSession(); });
  window.addEventListener('focus',()=>s91RefreshSession());
}
async function authenticatedFetch(url, options){
  const request=options||{};
  request.headers=Object.assign({},request.headers||{});
  const send=async fresh=>{
    const token=await s91AuthToken(fresh);
    if(token)request.headers.Authorization="Bearer "+token;else delete request.headers.Authorization;
    return fetch(url,request);
  };
  let response=await send(false);
  // A token that expired on the way (slow upload, server waking up) gets one retry with a fresh one.
  // A 401 is only raised by the sign-in check, before any data is written, so the retry cannot save twice.
  if(response.status===401)response=await send(true);
  if(response.status===401){
    await s91SignOut();
    throw new Error("Authentication required");
  }
  return response;
}


/* ---------- shared escaping helper (needed by the panel) ---------- */

function esc(q){return String(q==null?"":q).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;")}

/* ---------- API error messages + authenticated fetch ---------- */

/* A readable message for a failed API response. FastAPI validation errors arrive as a list ("detail":[{loc,msg}]),
   and a proxy error page (Render 502/503 while the service wakes up) has no JSON at all; neither should reach the
   person as a bare "HTTP 422" / "HTTP 502". */
/* The portal is up and working, just full. Say that, and say what it means for the thing the person
   was doing -- which differs: the admission guard turns a request away before the handler runs, so a
   rejected write changed nothing at all, while a rejected read simply has nothing to show yet. Do not
   promise a retry the client is not actually going to make. */
const S91_OVERLOADED_READ_MESSAGE="The portal is busy right now. Nothing was lost \u2014 retry in a few seconds.";
const S91_OVERLOADED_WRITE_MESSAGE="The portal is busy right now, so this was not saved. Nothing was changed \u2014 retry in a few seconds.";
const S91_HTTP_MESSAGES={400:"The request could not be processed. Check the entered values.",403:"You do not have permission to do this.",404:"This record was not found. It may have been removed — refresh the page.",408:"The request timed out. Please retry.",409:"This record was changed by someone else. Refresh and try again.",413:"The file is too large to upload.",415:"This file type is not supported.",422:"Some of the entered values are not valid.",429:"Too many requests at once. Wait a moment and retry.",500:"The server hit an unexpected error. Please retry; if it keeps happening, tell the O&M Head.",502:"The server is starting up or briefly unavailable. Please retry in a minute.",503:"The service is temporarily unavailable (it may be waking up). Please retry in a minute.",504:"The server took too long to respond. Please retry."};
function s91ApiErrorMessage(status,data,overloaded,isRead){
  // Checked before data.detail, not after: the guard's own 503 body carries a fixed generic phrase
  // ("The server is busy..."), so deferring to it would mean this branch never ran and the person
  // never learned whether their save went through.
  if(status===503&&overloaded)return isRead?S91_OVERLOADED_READ_MESSAGE:S91_OVERLOADED_WRITE_MESSAGE;
  const raw=data&&data.detail;
  if(typeof raw==="string"&&raw.trim())return raw;
  if(Array.isArray(raw)&&raw.length){
    const parts=raw.slice(0,3).map(item=>{
      const loc=(item&&Array.isArray(item.loc)?item.loc:[]).filter(x=>typeof x==="string"&&!["body","query","path"].includes(x));
      const field=loc.length?loc[loc.length-1].replace(/_/g," "):"";
      const msg=String((item&&item.msg)||"is not valid").replace(/^Value error,\s*/i,"");
      return field?field.charAt(0).toUpperCase()+field.slice(1)+": "+msg:msg;
    });
    return "Please check: "+parts.join("; ")+(raw.length>3?" (and "+(raw.length-3)+" more)":"");
  }
  if(raw&&typeof raw==="object"&&typeof raw.message==="string"&&raw.message)return raw.message;
  return S91_HTTP_MESSAGES[status]||"The request failed (HTTP "+status+"). Please retry.";
}
/* Identical GET requests already in flight share one network round trip (two modules asking for the same list at
   the same moment cost one request). Only the response *text* is shared: every caller parses its own copy, so one
   module changing its data can never change another's. Nothing is cached after the response arrives, and the map is
   cleared on sign-out, so no response outlives its request or crosses to another account. */
const S91_INFLIGHT=new Map();
function s91ClearInflight(){S91_INFLIGHT.clear();}
// A small bounded read queue prevents navigation bursts from exhausting the server pool.
let s91Reads=0;
const s91ReadQueue=[];
let s91CooldownUntil=0;
function s91Connection(state){
  if(typeof document==='undefined')return;
  const badge=document.querySelector('.ep-badge-live');
  if(!badge)return;
  const value=typeof navigator!=='undefined'&&navigator.onLine===false?'offline':state;
  badge.dataset.connection=value;
  badge.textContent={online:'Connected',offline:'Offline · last available data',slow:'Connection interrupted',busy:'Server busy'}[value]||'Connected';
  badge.title='Connection status only. Figures reflect the last successful data read.';
}
function s91ReadSlot(run,signal){
  return new Promise((resolve,reject)=>{
    if(s91ReadQueue.length>=64){reject(new Error('Too many pages loading. Please retry shortly.'));return;}
    let queueTimeout;
    const job=()=>{
      clearTimeout(queueTimeout);
      if(signal&&signal.aborted){reject(new DOMException('Aborted','AbortError'));return;}
      s91Reads++;
      Promise.resolve().then(run).then(resolve,reject).finally(()=>{s91Reads--;s91DrainReads();});
    };
    queueTimeout=setTimeout(()=>{const i=s91ReadQueue.indexOf(job);if(i>=0){s91ReadQueue.splice(i,1);reject(new Error('Page request is waiting for a busy connection. Retry shortly.'));}},15000);
    s91ReadQueue.push(job);s91DrainReads();
  });
}
function s91DrainReads(){
  const slow=typeof navigator!=='undefined'&&navigator.connection&&(navigator.connection.saveData||/2g|3g/.test(navigator.connection.effectiveType||''));
  while(s91Reads<(slow?2:5)&&s91ReadQueue.length)s91ReadQueue.shift()();
}
let s91NotifyTimer=null;
function s91WriteCommitted(){
  s91ClearInflight();
  window.Solar91PortalData?.invalidate();
  window.Solar91PortalAPI?.clearPlants?.();
  clearTimeout(s91NotifyTimer);
  s91NotifyTimer=setTimeout(()=>window.Solar91PortalData?.invalidate(true),180);
}
if(typeof window!=='undefined'&&typeof window.addEventListener==='function'){
  window.addEventListener('offline',()=>s91Connection('offline'));
  window.addEventListener('online',()=>{s91Connection('slow');window.Solar91PortalData?.invalidate(true);});
}

async function apiFetch(url,opts,latency){
  const now=()=>typeof performance!=="undefined"&&performance.now?performance.now():Date.now();
  const started=now();
  opts=Object.assign({},opts||{});opts.headers=Object.assign({"Accept":"application/json"},opts.headers||{});
  const method=String(opts.method||"GET").toUpperCase();
  const isRead=method==="GET"||method==="HEAD";
  const externalSignal=opts.signal;
  const managed=typeof s91ReadSlot==='function';
  if(!isRead&&typeof s91ClearInflight==='function')s91ClearInflight();
  if(typeof navigator!=='undefined'&&navigator.onLine===false){
    if(managed)s91Connection('offline');
    throw new Error('You are offline. Reconnect before '+(isRead?'loading this page.':'saving; no request was sent.'));
  }
  const inflight=method==="GET"&&!externalSignal&&!latency&&typeof S91_INFLIGHT!=="undefined"?S91_INFLIGHT:null;
  async function transport(){
    // A resume refresh started by visibilitychange may still be running: use its token, not the
    // stale one it is replacing. This is what keeps the first save after unlock off the 401 path.
    if(s91SessionRefresh){try{await s91SessionRefresh;}catch(e){}}
    const token=await s91AuthToken();
    if(token)opts.headers["Authorization"]="Bearer "+token;
    const isForm=(typeof FormData!=="undefined"&&opts.body instanceof FormData);
    if(opts.body&&typeof opts.body!=="string"&&!isForm)opts.body=JSON.stringify(opts.body);
    if(opts.body&&!isForm)opts.headers["Content-Type"]="application/json";
    // Bounded requests: a sleeping server must not leave the portal in a permanent spinner.
    // Never retry writes automatically; a timed-out write could already have committed.
    async function attempt(){
      const controller=new AbortController(),abortFromCaller=()=>controller.abort();
      if(externalSignal){
        if(externalSignal.aborted)controller.abort();
        else externalSignal.addEventListener("abort",abortFromCaller,{once:true});
      }
      const timeout=setTimeout(()=>controller.abort(),isRead?45000:60000);
      const fetchStarted=latency&&typeof performance!=="undefined"?performance.now():0;
      try{
        const response=await fetch(url,{...opts,signal:controller.signal});
        if(latency){latency.status=response.status;latency.serverTiming=response.headers.get("Server-Timing")||"";latency.contentLength=Number(response.headers.get("Content-Length"))||null}
        // The deadline includes the body download, not merely response headers.
        const body=response.status===204?'':typeof response.text==='function'?await response.text():JSON.stringify(await response.json());
        return {status:response.status,ok:response.ok,headers:response.headers,body};
      }finally{
        if(latency&&fetchStarted)latency.fetchMs+=performance.now()-fetchStarted;
        clearTimeout(timeout);if(externalSignal)externalSignal.removeEventListener("abort",abortFromCaller);
      }
    }
    let res, retried=false;
    const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
    if(managed&&isRead&&s91CooldownUntil>Date.now()){
      const wait=s91CooldownUntil-Date.now();
      if(wait>8000)throw new Error('Server busy. Please retry shortly.');
      await pause(wait);
    }
    try{res=await attempt();}
    catch(error){
      if(externalSignal&&externalSignal.aborted)throw error;
      if(!isRead){if(managed)s91Connection('slow');throw new Error('Connection interrupted. Check the record before retrying; the change may have been saved.');}
      retried=true;
      await pause(700+Math.random()*700);
      try{res=await attempt();}catch(retryError){if(externalSignal&&externalSignal.aborted)throw retryError;if(managed)s91Connection('slow');throw new Error('The server is unreachable or timed out. Retry once connectivity returns.');}
    }
    if([429,502,503,504].includes(res.status)){
      // Two different 503s reach here. Render returns one while the service wakes up, which takes
      // about a minute. The portal's own admission guard returns one with X-Solar91-Overload when
      // every request slot is taken, and asks for a retry in about three seconds. Telling someone
      // to "retry in a minute" when the server meant three seconds reads as an outage; saying so
      // calmly and accurately is the difference between waiting and reloading in frustration.
      if(res.status===503&&res.headers.get('X-Solar91-Overload')==='1')res.s91Overloaded=true;
      const header=res.headers.get('Retry-After');
      const seconds=header&&/^\d+$/.test(header)?Number(header)*1000:header?Math.max(0,Date.parse(header)-Date.now()):0;
      const delay=Math.max(Number.isFinite(seconds)?seconds:0,1000)+Math.random()*700;
      if(managed){s91CooldownUntil=Math.max(s91CooldownUntil,Date.now()+delay);s91Connection('busy');}
      if(isRead&&!retried&&delay<=8000){
        await pause(delay);
        try{res=await attempt();}catch(error){if(externalSignal&&externalSignal.aborted)throw error;if(managed)s91Connection('slow');throw new Error('The server did not respond. Please retry.');}
      }
    }
    // Expired-on-arrival token: retry with a fresh one before signing out (401 happens before any
    // write runs). Straight after a resume the client may itself still be re-establishing, so
    // an immediate getToken() returns null or the same stale token and the retry is wasted. Wait
    // for it to report ready first -- bounded, so a genuinely signed-out user is not left hanging.
    if(res.status===401){
      await s91SessionReady(4000);
      const fresh=await s91AuthToken(true);
      if(fresh){
        opts.headers["Authorization"]="Bearer "+fresh;
        try{res=await attempt();}catch(error){if(externalSignal&&externalSignal.aborted)throw error;throw new Error(isRead?"The server did not respond. Please retry.":"No connection. Check connectivity and verify whether the change was saved.");}
      }
    }
    if(res.status===401){
      // Genuinely expired. Keep whatever the engineer had typed before the shell is replaced by
      // the sign-in panel, otherwise a day record filled in at a plant is simply gone.
      try{window.Solar91Drafts?.captureAll();}catch(e){}
      if(typeof s91ClearInflight==='function')s91ClearInflight();
      try{await s91Supabase?.auth.signOut();}catch(e){}
      s91ShowSignIn("Your session expired while the app was in the background. Sign in again — anything you had typed is still here.");
      throw new Error(isRead
        ?"Authentication required"
        :"Your session expired, so this was not saved. Sign in again and your entry will still be here.");
    }
    return {status:res.status,ok:res.ok,text:res.body,serverTiming:res.headers.get("Server-Timing")||"",
            transferBytes:Number(res.headers.get("Content-Length"))||null,
            // Carried out of the retry block deliberately: the caller builds the user-facing message
            // and cannot see the headers. A successful retry replaces res, so the flag clears itself.
            s91Overloaded:!!res.s91Overloaded};
  }
  let pending=inflight?inflight.get(url):null;
  const shared=!!pending;
  if(!pending){
    pending=managed&&isRead?s91ReadSlot(transport,externalSignal):transport();
    if(inflight){
      inflight.set(url,pending);
      const done=()=>{if(inflight.get(url)===pending)inflight.delete(url);};
      pending.then(done,done);
    }
  }
  const perf=window.Solar91Perf&&window.Solar91Perf.enabled?window.Solar91Perf:null;
  let result;
  try{result=await pending;}
  catch(error){
    if(perf)perf.recordRequest(method,url,{status:0,clientMs:now()-started,shared});
    throw error;
  }
  const parseStarted=now();
  let data=null;
  if(result.status!==204){try{data=JSON.parse(result.text);}catch(e){
    if(result.ok){if(managed)s91Connection('slow');throw new Error(isRead?'Invalid server response. Please reload this page.':'Could not verify the saved response. Check the record before retrying.');}
    data={};
  }}
  if(perf)perf.recordRequest(method,url,{status:result.status,clientMs:now()-started,networkMs:parseStarted-started,
    parseMs:now()-parseStarted,bytes:result.text.length,transferBytes:result.transferBytes,serverTiming:result.serverTiming,shared});
  if(!result.ok){
    const err=new Error(s91ApiErrorMessage(result.status,data,result.s91Overloaded,isRead));err.status=result.status;err.data=data;err.overloaded=!!result.s91Overloaded;throw err;
  }
  if(managed){s91Connection('online');if(!isRead)s91WriteCommitted();}
  return data;
}

