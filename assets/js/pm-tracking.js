/* Solar91 PM: database-assigned checklist tracking and recurring schedule management. */
(function (global) {
  "use strict";
  const api = () => global.Solar91PortalAPI;
  const nav = () => global.Solar91PortalNav;
  const e = v => global.Solar91PortalFormat.escape(v == null ? "" : v);
  // Build YYYY-MM from the parts: some phone browsers format en-CA year+month as "12/2026",
  // which the tracking API rejects with "Use YYYY-MM for month".
  const todayMonth = () => {
    const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {timeZone:"Asia/Kolkata",year:"numeric",month:"2-digit"}).formatToParts(new Date()).map(x => [x.type, x.value]));
    return p.year + "-" + p.month;
  };
  const short = {"Inverter":"Inverter","ACCB":"ACCB","IDT Transformer":"IDT","VCB":"VCB","4 Pole + ACDB":"4 Pole + ACDB","Aux. Transformer":"Aux. Transformer","Transmission line":"TX line","GSS VCB & Kiosk":"GSS VCB & Kiosk","GSS Switchyard":"GSS Switchyard","Earth pit":"Earth pit","Miscellaneous":"Misc."};
  // The short code shown under each equipment column's name in the matrix header.
  const shortCode = {"Inverter":"INV","ACCB":"AC","IDT Transformer":"IDT","VCB":"VCB","4 Pole + ACDB":"4P/AC","Aux. Transformer":"AT","Transmission line":"TX","GSS VCB & Kiosk":"GSS/VCB","GSS Switchyard":"GSS/SY","Earth pit":"EP","Miscellaneous":"MISC"};
  const statuses = ["Approved","Pending approval","Overdue","Returned","Locked","Due today","Scheduled","Permission requested","Permission granted","Permission denied","Not assigned","Existing work order"];
  const tones = {"Approved":"green","Pending approval":"amber","Overdue":"red","Returned":"orange","Locked":"purple","Due today":"today-tone","Scheduled":"blue","Not assigned":"neutral","Existing work order":"neutral","Existing completed":"green","Existing plan":"neutral"};
  const statusTone = a => tones[a.label] || "neutral";
  let rememberedMonth = "", active = null, portfolioMemo = null;
  const roleName = a => a?.role || "";
  const dlabel = v => v ? new Intl.DateTimeFormat("en-IN",{day:"numeric",month:"short",year:"numeric",timeZone:"UTC"}).format(new Date(v.slice(0,10)+"T00:00:00Z")) : "—";
  const mlabel = v => new Intl.DateTimeFormat("en-IN",{month:"long",year:"numeric",timeZone:"UTC"}).format(new Date(v+"-01T00:00:00Z"));
  /** When a photo was captured, in plant time. Before and After are only evidence if they are apart. */
  const stamp = v => {
    if(!v) return "";
    const parsed = new Date(v);
    return Number.isNaN(parsed.getTime()) ? "" : new Intl.DateTimeFormat("en-IN",{
      timeZone:"Asia/Kolkata", day:"2-digit", month:"short", hour:"2-digit", minute:"2-digit"
    }).format(parsed);
  };
  const monthKey = v => v && /^\d{4}-\d{2}$/.test(v) ? v : "";
  const dateKey = (v, month) => {
    if (!v || !/^\d{4}-\d{2}-\d{2}$/.test(v) || v.slice(0, 7) !== month) return "";
    const parsed = new Date(v + "T00:00:00Z");
    return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === v ? v : "";
  };
  const shift = (v,n) => {const t=new Date(v+"-01T00:00:00Z"); t.setUTCMonth(t.getUTCMonth()+n); return t.toISOString().slice(0,7);};
  // Opening a plant's calendar leaves the all-plants dashboard behind; coming back puts it back
  // as it was - same search, filters, layout and scroll position. One-shot: the next portfolio
  // render consumes it, so an unrelated later visit still opens clean.
  const keepPortfolio = s => {if(s.siteCode||s.view==="calendar")return;portfolioMemo={query:s.query,status:s.status,equipment:s.equipment,day:s.day,selectedDate:s.selectedDate,compliance:s.compliance,plan:s.plan,sort:s.sort,kpiFilter:s.kpiFilter,layout:s.layout,filtersOpen:s.filtersOpen,pmPlantView:s.pmPlantView,scroll:global.scrollY||global.pageYOffset||0};};
  function takePortfolio(s) {
    if(!portfolioMemo)return;
    const m=portfolioMemo; portfolioMemo=null;
    s.query=m.query;s.status=m.status;s.equipment=m.equipment;s.day=m.day;s.selectedDate=m.selectedDate?.slice(0,7)===s.month?m.selectedDate:"";s.compliance=m.compliance;s.plan=m.plan;s.sort=m.sort||"progress";s.kpiFilter=m.kpiFilter||"";s.layout=m.layout;s.filtersOpen=m.filtersOpen;s.pmPlantView=m.pmPlantView||s.pmPlantView;s.restoreScroll=m.scroll;
  }
  const toTop = () => {if(typeof global.scrollTo==="function")global.scrollTo(0,0);};
  const btn = (label,action,extra="",primary=false,cls="") => `<button type="button" class="s91pm-btn${primary?" s91pm-primary":""}${cls?" "+cls:""}" data-pmx="${e(action)}" ${extra}>${e(label)}</button>`;
  const pill = (label,tone) => `<span class="s91pm-pill s91pm-${tone||tones[label]||"neutral"}">${e(label)}</span>`;
  const option = (value,label,current) => `<option value="${e(value)}"${value===current?" selected":""}>${e(label)}</option>`;
  const count = (r, predicate) => r.filter(predicate).length;
  const stats = r => ({total:r.length,approved:count(r,a=>a.status==="Approved"),pending:count(r,a=>a.status==="Pending approval"),returned:count(r,a=>a.status==="Returned"),late:count(r,a=>a.late),locked:count(r,a=>!!a.blocker),requests:count(r,a=>a.permission==="Requested"&&!!a.blocker)});
  // Only activities whose own scheduled date has not arrived can still be sequence-locked.
  function distribution(r){const result={Approved:0,"Pending approval":0,Returned:0,Overdue:0,Scheduled:0};for(const a of r){const state=a.status==="Approved"?"Approved":a.status==="Pending approval"?"Pending approval":a.status==="Returned"?"Returned":a.late?"Overdue":"Scheduled";result[state]++;}return result;}
  function statusSegments(r){const parts=Object.entries(distribution(r)).filter(([,n])=>n);const desc=parts.map(([label,n])=>`${label}: ${n}`).join(' · ');return `<div class="s91pm-segments" role="img" aria-label="${e(desc)}" title="${e(desc)}">${parts.map(([label,n])=>`<i class="s91pm-seg-${tones[label]}" style="flex:${n}"></i>`).join('')}</div><small class="s91pm-segment-label">${parts.map(([label,n])=>`${e(label)} ${n}`).join(' · ')}</small>`;}

  const pct = s => s.total?Math.round(s.approved/s.total*100):null;
  const matches = (a,s) => (!s.equipment||a.equipment===s.equipment) && (!s.status||(s.status==="Overdue"?a.late||a.label==="Overdue":s.status==="Locked"?!!a.blocker||a.label==="Locked":s.status.startsWith("Permission ")?a.permission?.toLowerCase()===s.status.slice(11):a.label===s.status)) && (!s.day||a.date===s.day) && (!s.query||[a.equipment,a.equipment_id,a.label,a.date,a.reference].join(" ").toLowerCase().includes(s.query.toLowerCase()));
  function category(a, month) {
    const v=String(a.planPhase||a.equipmentType||a.title||"");
    if(month<"2026-12"&&v==="GSS visit")return v;
    const map={"ACCB Panel":"ACCB","VCB Panel":"VCB","Transformer":"IDT Transformer","Earthing":"Earth pit","4 Pole":"4 Pole + ACDB","ACDB":"4 Pole + ACDB","Aux. Transformer + ACDB":"Aux. Transformer","VCB - GSS side":"GSS VCB & Kiosk","4 Pole - GSS side":"GSS VCB & Kiosk","Switchyard":"GSS Switchyard","GSS visit":"GSS VCB & Kiosk"};
    return map[v]||v;
  }
  function enrich(s) {
    const byCode=new Map(s.data.plants.map(p=>[p.site_code,p]));
    const assigned=new Set(s.data.activities.map(a=>`${a.plant_id}|${a.equipment}|${a.date}`));
    s.activities=s.data.activities.map(a=>({...a,source:"tracking",
      checks:a.checks||s.data.templates?.[a.equipment]||[],
      equipment_id:a.equipment==="4 Pole + ACDB + Aux. TX"&&a.equipment_id==="4 Pole — structure inspection"?"4 Pole + ACDB + Aux. TX — plant visit":a.equipment_id}));
    s.legacy=s.data.legacy.map(a=>{
      const p=byCode.get(a.plantSiteCode), equipment=category(a,s.month), marker=a.source==="cycle_plan";
      return {id:"legacy:"+a.id,plant_id:p?.id,equipment,equipment_id:marker?(a.title+(a.cyclePlanState==="chained"?" · runs":"")):a.title,date:a.date,
        label:marker?(s.data.covered.includes(equipment)?"Not assigned":"Existing plan"):a.status==="Completed"?"Existing completed":a.status==="Overdue"?"Overdue":"Existing work order",
        status:a.status,late:!marker&&a.status==="Overdue",source:marker?"plan":"legacy",reference:a.reference,raw:a};
    }).filter(a=>a.plant_id&&!(a.source==="plan"&&assigned.has(`${a.plant_id}|${a.equipment}|${a.date}`)));
    s.byPlant=indexRows(s.activities);s.oldByPlant=indexRows(s.legacy);
  }
  function indexRows(rows) {const map=new Map();for(const a of rows){if(!map.has(a.plant_id))map.set(a.plant_id,[]);map.get(a.plant_id).push(a);}return map;}
  function rollup(s,p) {return s.byPlant.get(p.id)||[];}
  function old(s,p) {return s.oldByPlant.get(p.id)||[];}
  function plantStatus(r,p) {
    const n=stats(r);
    if(!n.total)return p.configured?"Awaiting assignment":"Not planned";
    if(n.approved===n.total)return "Completed";
    if(n.late)return "Overdue";
    if(n.returned)return "Returned";
    if(n.pending)return "Pending approval";
    if(!n.approved)return "Not started";
    return "On track";
  }
  function plantTone(status) {return {"Completed":"green","On track":"green","Pending approval":"amber","Returned":"orange","Not started":"neutral","Overdue":"red","Awaiting assignment":"neutral","Not planned":"neutral"}[status]||"neutral";}
  const complianceLabels={on_schedule:"On schedule",behind:"Behind",not_started:"Not started",not_planned:"Not planned"};
  const complianceTones={on_schedule:"green",behind:"red",not_started:"amber",not_planned:"neutral"};
  const complianceBadge=p=>p.compliance?pill(complianceLabels[p.compliance]||p.compliance,complianceTones[p.compliance]||"neutral"):"";
  function progress(r) {
    const n=stats(r),p=pct(n);
    return `<div class="s91pm-progress"><div class="s91pm-ring" style="--p:${p||0}%;--ring:${n.late?'#c73528':n.pending?'#a35b05':'#00542a'}"><b>${p===null?'—':p+'%'}</b></div><div><strong>${n.approved} / ${n.total}</strong><small>approved activities</small><div class="s91pm-bar"><i style="width:${p||0}%"></i></div></div></div>`;
  }
  function kpis(s,rows,portfolio) {
    const n=stats(rows), plants=s.data.plants, planned=plants.filter(p=>p.configured||rollup(s,p).length||old(s,p).length).length;
    const arr=[portfolio?["Plants planned",`${planned} / ${plants.length}`,s.selectedDate||s.compliance?"Within selected filters":"Cycle plan or schedule","green","planned"]:["Approved progress",pct(n)===null?"—":pct(n)+"%",`${n.approved} of ${n.total} approved`,"green"],
      ["Scheduled",n.total,"Scheduled activities","blue","scheduled"],["Approved",n.approved,"Approved activities","green","Approved"],["Pending approval",n.pending,"Awaiting O&M Head","amber","Pending approval"],["Overdue",n.late,"Past due · not approved","red","Overdue"],["Locked",n.locked,`${n.requests} permission request${n.requests===1?'':'s'}`,"purple","Locked"]];
    return `<div class="s91pm-kpis">${arr.map(([t,v,sub,c,filter])=>{
      const active=filter==="planned"?s.plan==="planned":filter==="scheduled"?s.kpiFilter==="scheduled":s.status===filter;
      const attrs=portfolio?` type="button" data-pmx="kpi-filter" data-filter="${e(filter)}" aria-pressed="${active}"`:"";
      const tag=portfolio?"button":"div";
      return `<${tag} class="s91pm-kpi s91pm-accent-${c}${portfolio&&active?" is-active":""}"${attrs}><span>${e(t)}</span><strong>${e(v)}</strong><small>${e(sub)}</small></${tag}>`;
    }).join("")}</div>`;
  }
  function updatedLabel(s){return s.data?.as_of?"Data checked "+new Intl.DateTimeFormat("en-IN",{timeZone:"Asia/Kolkata",day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"}).format(new Date(s.data.as_of)):"Data time unavailable";}
  // Reachable from the portfolio-wide overview (any plant, picked from a dropdown) and, additively,
  // from an individual plant's own PM calendar (that plant only, pre-selected and locked -- see
  // openSchedule's lockedPlant). Both open the one existing editor and its one existing save route.
  const canManageSchedule = s => ["O&M Head","Assignee"].includes(s.data?.role) &&
    ((!s.siteCode && s.view === "overview") || (!!s.siteCode && s.view === "calendar"));
  function header(s,p) {
    const title=s.view==="calendar"?(p?p.name+" · PM calendar":"PM calendar"):p?p.name:"Preventive Maintenance";
    // Portfolio view (all plants, not the calendar) no longer carries a "PORTFOLIO VIEW" eyebrow
    // label -- the page title already says what it is, same reasoning as the subtitle below.
    const isPortfolioHome=!p&&s.view!=="calendar";
    const eyebrow=s.view==="calendar"?"PLANT CALENDAR":p?"PLANT PREVENTIVE MAINTENANCE":"";
    // Portfolio view carries no subtitle: the page title says what it is. A plant still names
    // its site code and PM Assignee, which are facts about that plant and not a description.
    const sub=p?p.site_code+" · PM Assignee: "+(p.pm_assignee||"Unassigned"):"";
    const back=s.view==="calendar"?btn(s.calendarParent==="overview"?"← Back to all plants":"← Back to plant tracker","back-calendar"):p?btn(s.parent==="plants"?"← Plant details":"← All plants","back-plant"):"";
    const summaryExportBtn=!p?`<button type="button" class="s91pm-btn s91pm-outline" data-pmx-export-summary title="Export plant summary as XLSX (two sheets: summary + equipment matrix)">Export Summary XLSX</button>`:"";
    const plantView=isPortfolioHome&&s.isAssignee?`<label class="ep-issues__date-month"><span>PM plant view</span><select class="ep-issues__date-period" data-pmx-filter="pmPlantView" aria-label="PM plant view">${option("mine","My PM Plants",s.pmPlantView)}${option("all","All PM Plants",s.pmPlantView)}</select></label>`:"";
    return `<header class="s91pm-head${isPortfolioHome?" s91pm-head--portfolio":""}"><div><div class="s91pm-breadcrumb">${back}</div>${eyebrow?`<small class="s91pm-eyebrow">${e(eyebrow)}</small>`:""}<h1>${e(title)}</h1>${sub?`<p>${e(sub)}</p>`:''}</div><div class="s91pm-head-actions">${plantView}${!p&&s.view!=="calendar"?"":`<label>Period<input type="month" data-pmx-filter="month" value="${e(s.month)}" aria-label="Month"></label>`}${p&&s.view!=="calendar"?btn("Open PM calendar →","calendar","",true):""}${canManageSchedule(s)?btn("Manage PM schedule","schedule-editor","",true):""}${summaryExportBtn}${btn("Export","export")}${btn("Refresh","reload")}</div></header>`;
  }
  function legend() {return `<div class="s91pm-legend">${["Approved","Pending approval","Overdue","Returned","Locked","Due today","Scheduled","Not assigned"].map(x=>pill(x)).join("")}${pill("Permission granted","blue")}${pill("Existing plan / work order","neutral")}</div>`;}
  function viewToggle(s){return `<div class="s91pm-toggle">${btn("Matrix","layout",`data-layout="matrix" aria-pressed="${s.layout==='matrix'}"`)}${btn("Cards","layout",`data-layout="cards" aria-pressed="${s.layout==='cards'}"`)}</div>`;}
  function filters(s,portfolio) {
    const cat=s.data.categories;
    const dateOptions=Array.from(new Set([...s.activities,...s.legacy].map(a=>a.date))).sort();
    return `<div class="s91pm-filters${portfolio?' s91pm-filters-portfolio':''}${s.filtersOpen?' is-expanded':''}">${portfolio?`<label>Period<input type="month" data-pmx-filter="month" value="${e(s.month)}" aria-label="Month"></label><label>Date<input type="date" data-pmx-filter="selectedDate" value="${e(s.selectedDate)}" min="${e(s.month)}-01" max="${e(new Date(new Date(shift(s.month,1)+"-01T00:00:00Z").getTime()-86400000).toISOString().slice(0,10))}" aria-label="Scheduled date"></label>`:""}<input type="search" placeholder="${portfolio?'Search plant or code':'Search equipment or ID'}" aria-label="Search" data-pmx-filter="query" value="${e(s.query)}">${portfolio?`<button type="button" class="s91pm-btn s91pm-filter-toggle" data-pmx="filters-toggle" aria-expanded="${!!s.filtersOpen}">${s.filtersOpen?'Fewer filters':'More filters'}${[s.plan!=='all',s.equipment,s.status,s.compliance].filter(Boolean).length?' ('+[s.plan!=='all',s.equipment,s.status,s.compliance].filter(Boolean).length+')':''}</button>`:""}${portfolio?`<select aria-label="Plant planning filter" data-pmx-filter="plan">${option("planned","Planned plants",s.plan)}${option("all","All plants",s.plan)}${option("unplanned","Not planned",s.plan)}</select>`:""}${portfolio?`<select aria-label="Sort plants" data-pmx-filter="sort">${option("progress","Sort: most completed first",s.sort)}${option("code","Sort: A–Z by site code",s.sort)}${option("updated","Sort: recently updated",s.sort)}</select>`:""}<select aria-label="Equipment" data-pmx-filter="equipment">${option("","All equipment",s.equipment)}${cat.map(x=>option(x,x,s.equipment)).join("")}</select><select aria-label="Status" data-pmx-filter="status">${option("","All statuses",s.status)}${statuses.concat(["Existing plan","Existing completed"]).map(x=>option(x,x,s.status)).join("")}</select>${portfolio?`<select aria-label="Compliance" data-pmx-filter="compliance">${option("","All compliance",s.compliance)}${option("on_schedule","On schedule",s.compliance)}${option("behind","Behind",s.compliance)}${option("not_started","Not started",s.compliance)}${option("not_planned","Not planned",s.compliance)}</select>`:`<select aria-label="Scheduled date" data-pmx-filter="day">${option("","All dates",s.day)}${dateOptions.map(x=>option(x,dlabel(x),s.day)).join("")}</select>`}${btn("Clear filters","clear")}</div>`;
  }
  function cell(s,p,cat,compact=false) {
    const filter=a=>a.equipment===cat&&(!s.selectedDate||matches(a,{...s,query:""}));const r=rollup(s,p).filter(filter), l=old(s,p).filter(filter), n=stats(r);
    const listed=s.selectedDate?r.filter(a=>matches(a,{...s,query:""})):r;
    if(!r.length) {
      if(l.length) return `<div class="s91pm-cell s91pm-cell-neutral"><b>${l.some(a=>a.label==='Not assigned')?'Not assigned':l.some(a=>a.source==='legacy')?'Existing':'Plan only'}</b>${compact?'':`<small>${l.length} record${l.length===1?'':'s'}</small>`}</div>`;
      return `<span class="s91pm-muted">—</span>`;
    }
    const c=n.approved===n.total?"green":n.late?"red":n.returned?"orange":n.pending?"amber":n.locked?"purple":"blue";
    const text=n.approved===n.total?"Approved":n.late?`${n.late} overdue`:n.returned?`${n.returned} returned`:n.pending?`${n.pending} review`:n.locked?`${n.locked} locked`:"Scheduled";
    return `<div class="s91pm-cell s91pm-cell-${c}"><div><b>${n.approved}/${n.total}</b><span>${e(text)}</span></div>${statusSegments(r)}${n.locked?`<small>${n.locked} locked (overlap)</small>`:""}${s.selectedDate?`<small class="s91pm-day-units">${listed.map(a=>e(a.equipment_id)).join(", ")}</small>`:""}</div>`;
  }
  function compactPortfolioCell(s,p,cat) {
    const match=a=>a.equipment===cat&&(!s.selectedDate||matches(a,{...s,query:""}));
    const r=rollup(s,p).filter(match),l=old(s,p).filter(match),n=stats(r);
    // Nothing assigned here. The cards keep their bare dash; the matrix gets a cell of the same
    // size as every other one, hatched and in the neutral tone, so the grid stays aligned. It
    // carries no data-status (there is no status to filter the board down to), exactly as before.
    if(!n.total)return s.layout==='cards'?'<span class="s91pm-muted">—</span>':`<button type="button" class="s91pm-cell-link s91pm-matrix-cell s91pm-cell-neutral s91pm-matrix-cell-empty" data-pmx="equipment-detail" data-code="${e(p.site_code)}" data-cat="${e(cat)}" title="${l.length?'Not assigned / existing plan':'Not planned'}"><span class="s91pm-matrix-cell-count">${cellGlyph('none')}</span><span class="s91pm-matrix-cell-state">Not scheduled</span></button>`;
    const counts={approved:0,review:0,returned:0,overdue:0,scheduled:0};
    r.forEach(a=>{const key=a.status==='Approved'?'approved':a.status==='Returned'?'returned':a.status==='Pending approval'?'review':a.late?'overdue':'scheduled';counts[key]++;});
    const labels={approved:'Approved',review:'Awaiting review',returned:'Returned',overdue:'Overdue',scheduled:'Scheduled'};
    const description=Object.entries(counts).filter(([,v])=>v).map(([k,v])=>`${v} ${labels[k]}`).join(' · ')+(n.locked?` · ${n.locked} locked`:'' )+(n.late?` · ${n.late} past due (may overlap)`:'');
    const tone=n.approved===n.total?'green':n.late?'red':n.returned?'red':n.pending?'amber':'blue';
    if(s.layout==='cards'){
      const body=`<strong>${n.approved}/${n.total}</strong><span class="s91pm-compact-dot s91pm-accent-${tone}" aria-label="${e(description)}"></span>`;
      return `<div class="s91pm-compact-cell" title="${e(description)}">${body}</div>`;
    }
    // "Awaiting review" (amber) is its own status, separate from "Pending" (blue: not yet
    // due) -- a record that was submitted but is not yet approved by the O&M Head. The cell
    // also carries its tone class (s91pm-{tone}) on the button itself, not only on its inner
    // parts, so the box's border/background/glyph colors (--pm-edge/--pm-light/--pm-line)
    // actually switch with the status instead of always resolving to the CSS's green default.
    // The slots are: full status name (tooltip, aria-label, legend), tone, the status this cell
    // filters the board down to when clicked, the glyph, and the line printed under the count.
    // That line names a number, not just a word, so "2 overdue" reads without the tooltip. The
    // percentage still rides in the aria-label; on screen it belongs to the PM Progress column.
    const percent=pct(n),state=n.approved===n.total?["Done","green","Approved","done","Complete"]
      :n.late?["Overdue","red","Overdue","overdue",`${n.late} overdue`]
      :n.returned?["Returned","orange","Returned","returned",`${n.returned} returned`]
      :n.pending?["Awaiting review","amber","Pending approval","review",`${n.pending} approval`]
      :n.locked?["Locked","purple","Locked","locked",`${n.locked} locked`]
      :["Pending","blue","Scheduled","pending",`${counts.scheduled} pending`];
    const label=`${cat} at ${p.name}: ${n.approved} of ${n.total} approved, ${percent}%, ${state[0]}`;
    return `<button type="button" class="s91pm-cell-link s91pm-matrix-cell s91pm-cell-${state[1]}" title="${e(description)}" aria-label="${e(label)}" data-pmx="equipment-detail" data-code="${e(p.site_code)}" data-cat="${e(cat)}" data-status="${e(state[2])}"><span class="s91pm-matrix-cell-count">${cellGlyph(state[3])}<strong>${n.approved}/${n.total}</strong></span><span class="s91pm-matrix-cell-state">${e(state[4])}</span></button>`;
  }
  // One glyph per matrix cell state: inline SVG in currentColor, no icon font and no new
  // asset. Decorative only -- the cell's own status line, title and aria-label say what it is.
  const GLYPHS = {
    done:'<path d="m5 12.5 4.5 4.5L19 7"/>',
    pending:'<circle cx="12" cy="12" r="4.4" fill="currentColor" stroke="none"/>',
    review:'<circle cx="12" cy="12" r="7.6"/><path d="M12 7.6V12l3 1.9"/>',
    overdue:'<path d="M12 6.2v7"/><circle cx="12" cy="17.2" r="1.15" fill="currentColor" stroke="none"/>',
    returned:'<path d="M4.4 11.2a7.6 7.6 0 1 1 2.5 6"/><path d="M4.4 5.6v5.6H10"/>',
    locked:'<rect x="5.6" y="10.6" width="12.8" height="8.8" rx="1.6"/><path d="M8.6 10.6V8.2a3.4 3.4 0 0 1 6.8 0v2.4"/>',
    none:'<path d="M7.5 12h9"/>'
  };
  const cellGlyph = kind => `<svg class="s91pm-cell-glyph" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${GLYPHS[kind]}</svg>`;
  function matrixIcon(cat) {
    const bolt='<path d="M13 2 4 14h6l-1 8 11-12h-7l1-8z"/>';
    const panel='<rect x="3" y="5" width="18" height="14" rx="1"/><path d="M3 11h18M9 5v14M15 5v14"/>';
    const ground='<path d="M12 3v11M5 10h14M7 14h10M9 18h6"/>';
    const tower='<path d="m12 3-5 18M12 3l5 18M5 9h14M4 14h16M8 5h8"/>';
    const line='<path d="M12 3v18M5 8h14M7 14h10M9 3h6"/>';
    const wrench='<path d="M14 6a5 5 0 0 0-6 6l-5 5 4 4 5-5a5 5 0 0 0 6-6l-3 3-3-3z"/>';
    const path=cat==="Earth pit"?ground:cat==="GSS visit"?tower:cat==="Transmission line"?line:cat==="Miscellaneous"?wrench:cat==="Inverter"||cat==="IDT Transformer"?bolt:panel;
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${path}</svg>`;
  }
  function matrixProgress(rows) {
    const n=stats(rows), percent=pct(n);
    if(percent===null)return '<span class="s91pm-muted">—</span>';
    return `<div class="s91pm-matrix-progress"><div><strong>${n.approved} / ${n.total}</strong><b>${percent}%</b></div><span class="s91pm-matrix-progress-track" aria-hidden="true"><i style="width:${percent}%"></i></span><small>${n.approved} / ${n.total} Completed</small></div>`;
  }
  function compactAttention(r,p){const st=plantStatus(r,p);return pill(st,plantTone(st));}
  function equipmentDetail(s){const p=s.data.plants.find(x=>x.site_code===s.matrixPlant);if(!p||!s.matrixCat)return '';const match=x=>x.equipment===s.matrixCat&&(!s.selectedDate||matches(x,{...s,query:""}));const r=rollup(s,p).filter(match),l=old(s,p).filter(match),n=stats(r);return `<section class="s91pm-note s91pm-matrix-detail"><div class="s91pm-section-head"><div><h3>${e(p.name)} · ${e(s.matrixCat)}</h3><p>${n.approved}/${n.total} approved · ${n.pending} pending review · ${n.returned} returned · ${n.late} overdue</p></div>${btn('Close','equipment-close')}</div>${[...r,...l].map(a=>`<div class="s91pm-matrix-unit"><span><b>${e(a.equipment_id)}</b> · ${e(dlabel(a.date))} · ${e(a.label)}</span>${btn('Open activity','event',`data-id="${e(a.id)}" data-code="${e(p.site_code)}"`)}</div>`).join('')||'<p>No assigned checklist or existing plan.</p>'}</section>`;}

  function portfolio(s) {
    const rows=s.data.plants.filter(p=>{
      const r=rollup(s,p),l=old(s,p),planned=p.configured||r.length||l.length;
      return (s.kpiFilter!=="scheduled"||r.length>0)&&
        (!s.selectedDate||[...r,...l].some(a=>a.date===s.selectedDate))&&
        (s.plan==="all"||(s.plan==="planned"?planned:!planned))&&
        (!s.query||`${p.name} ${p.site_code} ${p.district} ${p.pm_assignee||""}`.toLowerCase().includes(s.query.toLowerCase()))&&
        (!s.status&&!s.equipment||[...r,...l].some(a=>matches(a,{...s,query:""})));
    });
    // Default order: the plants furthest along this month come first -- ranked on the approved
    // share of the work assigned to them, the very figure the PM Progress column shows. Equal
    // shares fall to whoever approved more activities, then to site code. A plant with nothing
    // assigned has no share to rank, so it keeps its alphabetical place at the bottom. The sort
    // filter still offers "code" (plain A-Z) and "updated" (latest submission or review first).
    const byCode=(x,y)=>x.site_code.localeCompare(y.site_code,undefined,{numeric:true,sensitivity:"base"});
    if(s.sort==="code")rows.sort(byCode);
    else if(s.sort==="updated")rows.sort((a,b)=>{
      const at=a.last_pm_at||"",bt=b.last_pm_at||"";
      if(at!==bt)return at&&bt?bt.localeCompare(at):(at?-1:1);
      return byCode(a,b);
    });
    else{
      // One stats pass per plant, kept outside the comparator so sorting stays O(n log n)
      // comparisons over cached figures rather than re-counting a plant's rows each compare.
      const done=new Map(rows.map(p=>{const n=stats(rollup(s,p));return [p.id,{percent:pct(n),approved:n.approved}];}));
      rows.sort((a,b)=>{
        const x=done.get(a.id),y=done.get(b.id);
        if(x.percent===null||y.percent===null)return x.percent===y.percent?byCode(a,b):(x.percent===null?1:-1);
        return y.percent-x.percent||y.approved-x.approved||byCode(a,b);
      });
    }
    const cats=s.equipment?[s.equipment]:s.data.categories;
    return header(s)+kpis(s,s.activities,true)+`<div class="s91pm-panel s91pm-portfolio-clean"><div class="s91pm-section-head"><div><h2>Plant-wise maintenance</h2></div>${viewToggle(s)}</div>${s.selectedDate?`<div class="s91pm-note s91pm-date-scope" role="status">Showing work scheduled on ${e(dlabel(s.selectedDate))}.${btn("Clear date","clear-date")}</div>`:""}${filters(s,true)}<div class="s91pm-compact-legend"><span>Approved / assigned</span><span><i class="s91pm-track-approved"></i> Approved</span><span><i class="s91pm-track-review"></i> Awaiting review</span><span><i class="s91pm-track-returned"></i> Returned</span><span><i class="s91pm-track-overdue"></i> Overdue</span><span><i class="s91pm-track-scheduled"></i> Scheduled</span></div>`+
      (!rows.length?`<div class="s91pm-empty" role="status">${s.selectedDate?`No plants have work scheduled on ${e(dlabel(s.selectedDate))} that matches these filters.`:"No plants match these filters."}</div>`:
      s.layout==="cards"?`<div class="s91pm-cards">${rows.map(p=>{const r=rollup(s,p),st=plantStatus(r,p);return `<button type="button" class="s91pm-plantcard s91pm-accent-${plantTone(st)}" data-pmx="plant" data-code="${e(p.site_code)}"><div class="s91pm-cardhead"><strong>${e(p.name)}</strong><small>${e(p.site_code)} · ${e(p.pm_assignee||"PM unassigned")}</small></div>${progress(r)}<div class="s91pm-mini-grid">${cats.map(c=>`<div><small>${e(short[c]||c)}</small>${compactPortfolioCell(s,p,c)}</div>`).join("")}</div><div class="s91pm-compact-attention">${compactAttention(r,p)}</div></button>`;}).join("")}</div>`:
      `<div class="s91pm-scroll" tabindex="0" role="region" aria-label="Plant maintenance matrix, scroll for more columns"><table class="s91pm-matrix"><thead><tr><th>Plant</th><th>PM Progress</th>${cats.map(c=>`<th class="s91pm-matrix-category" title="${e(c)}"><span>${matrixIcon(c)}</span><b>${e(short[c]||c)}</b>${shortCode[c]?`<i>${e(shortCode[c])}</i>`:""}</th>`).join("")}<th class="s91pm-matrix-overall">Overall Status</th></tr></thead><tbody>${rows.map(p=>{const r=rollup(s,p),st=plantStatus(r,p);return `<tr><th><button class="s91pm-plant-link" data-pmx="plant" data-code="${e(p.site_code)}">${e(p.name)}<small>${e(p.site_code)} · ${e(p.pm_assignee||"PM unassigned")}</small></button></th><td>${matrixProgress(r)}</td>${cats.map(c=>`<td>${compactPortfolioCell(s,p,c)}</td>`).join("")}<td><div class="s91pm-compact-attention">${compactAttention(r,p)}</div></td></tr>`;}).join("")}</tbody></table></div>`)+equipmentDetail(s)+`</div>`;
  }
  function statusBadges(a) {return pill(a.label,statusTone(a))+(a.permission==="Granted"?pill("Permission granted","blue"):a.permission==="Requested"?pill("Permission requested","amber"):a.permission==="Denied"?pill("Permission denied","red"):"")+(a.late&&a.label!=="Overdue"?pill("Past due","red"):"");}
  const catTone = status => ({"Completed":"green","On track":"green","Pending approval":"amber","Overdue":"red","Returned":"orange","Locked":"purple"}[status]||"neutral");
  function catStatus(n,hasLegacy,covered) {
    if(!n.total)return hasLegacy?(covered?"Not assigned":"Existing workflow"):"Not scheduled";
    if(n.approved===n.total)return "Completed";
    if(n.late)return "Overdue";
    if(n.returned)return "Returned";
    if(n.pending)return "Pending approval";
    if(n.locked)return "Locked";
    return "On track";
  }
  /** The activity this equipment is waiting on: the next unapproved one due, else the oldest. */
  function nextDue(rows,today) {
    const open=rows.filter(a=>a.status!=="Approved").sort((a,b)=>a.date.localeCompare(b.date));
    return open.find(a=>a.date>=today)||open[0]||null;
  }
  function miniBar(n) {
    const p=pct(n);
    return `<div class="s91pm-mini"><b>${p===null?'—':p+'%'}</b><div class="s91pm-bar"><i style="width:${p||0}%"></i></div></div>`;
  }
  /** One equipment category's own units, listed inside its register row only once expanded. */
  function unitRows(s,rows) {
    if(!rows.length)return '<p class="s91pm-foot">No activity of this equipment matches the selected filters.</p>';
    return `<table class="s91pm-subtable"><thead><tr><th>Unit ID</th><th>Scheduled date</th><th>Status</th><th>Inspected by</th><th>Inspection date</th><th>Next action</th></tr></thead><tbody>${rows.map(a=>`<tr><td><strong>${e(a.equipment_id)}</strong></td><td>${dlabel(a.date)}</td><td><div class="s91pm-wrap">${statusBadges(a)}</div></td><td>${e(a.submitted_name||"—")}</td><td>${dlabel(a.inspected_on)}</td><td>${btn(a.can_review?"Review":a.can_submit?"Record PM":a.can_request?"Request permission":"Open in calendar","event",`data-id="${e(a.id)}"`)}<small>${a.photo_count==null?"Photos: —":`${a.photo_count} photo${a.photo_count===1?"":"s"}`}${a.reviewed_name?` · Reviewed: ${e(a.reviewed_name)}`:""}</small></td></tr>`).join("")}</tbody></table>`;
  }
  /**
   * Monthly activity register: one row per equipment category, counted from the plant's own
   * assigned activities, with that equipment's units expanded inline on request. Approved means
   * O&M Head approved - a submitted checklist awaiting review is never counted as completed.
   */
  function registerPanel(s,p,r,filtered) {
    const narrowing=!!(s.query||s.status||s.day), legacyRows=old(s,p);
    const cats=(s.equipment?[s.equipment]:s.data.categories).filter(c=>!narrowing||filtered.some(a=>a.equipment===c));
    const rows=cats.map((c,i)=>{
      const all=r.filter(a=>a.equipment===c), shown=filtered.filter(a=>a.equipment===c), n=stats(all);
      const open=s.open.has(c), id="s91pm-reg-"+i, due=nextDue(all,s.data.today);
      const status=catStatus(n,legacyRows.some(a=>a.equipment===c),s.data.covered.includes(c)), tone=catTone(status);
      const sub=(all.length?`${all.length} activit${all.length===1?'y':'ies'}`:'No assigned activity')+
        (narrowing&&shown.length!==all.length?` · ${shown.length} shown`:'')+
        (c.startsWith('4 Pole')?' · Four Pole · ACDB · Auxiliary TX':'');
      const dash='<span class="s91pm-muted">—</span>';
      return `<tr class="s91pm-reg-row s91pm-accent-${tone}${open?' s91pm-reg-on':''}" data-pmx="expand" data-cat="${e(c)}">`+
        `<th scope="row"><button type="button" class="s91pm-reg-toggle" data-pmx="expand" data-cat="${e(c)}" aria-expanded="${open}" aria-controls="${id}"><span class="s91pm-chev" aria-hidden="true"></span><span><b>${e(c)}</b><small>${e(sub)}</small></span></button></th>`+
        `<td><b class="s91pm-num">${n.approved} / ${n.total}</b></td><td>${miniBar(n)}</td>`+
        `<td class="s91pm-num">${n.pending||dash}</td><td class="s91pm-num">${n.late||dash}</td><td class="s91pm-num">${n.locked||dash}</td>`+
        `<td>${due?`${dlabel(due.date)}<small>${e(due.label)}</small>`:dash}</td>`+
        `<td>${pill(status,tone)}</td><td>${btn(open?"Hide details":"View details","expand",`data-cat="${e(c)}" aria-expanded="${open}" aria-controls="${id}"`)}</td></tr>`+
        `<tr class="s91pm-reg-detail" id="${id}"${open?'':' hidden'}><td colspan="9">${open?unitRows(s,shown):''}</td></tr>`;
    }).join("");
    return `<section class="s91pm-panel"><div class="s91pm-section-head"><div><h2>Monthly activity register</h2><p>Equipment-wise summary · ${r.length} assigned activities · approved completion only</p></div><div class="s91pm-head-actions">${s.open.size?btn("Collapse all","collapse-all"):""}${btn("Open PM calendar →","calendar","",true)}</div></div>${filters(s,false)}${legend()}<div class="s91pm-scroll"><table class="s91pm-reg"><thead><tr><th>Equipment category</th><th>Approved / Scheduled</th><th>Completion</th><th>Pending approval</th><th>Overdue</th><th>Locked</th><th>Next scheduled</th><th>Status</th><th>Details</th></tr></thead><tbody>${rows}</tbody></table>${!cats.length?'<div class="s91pm-empty">No equipment matches the selected filters.</div>':''}</div><p class="s91pm-foot">Open an equipment row for its individual units, their engineers and approval state. An activity's action opens its checklist in the calendar.</p></section>`;
  }
  function rowTable(s,rows) {
    return `<div class="s91pm-scroll"><table class="s91pm-table"><thead><tr><th>Scheduled date</th><th>Equipment / Unit ID</th><th>Status</th><th>Inspected by</th><th>Inspection date</th><th>Next action</th></tr></thead><tbody>${rows.map(a=>`<tr><td>${dlabel(a.date)}</td><td><strong>${e(a.equipment_id)}</strong><small>${e(a.equipment)}</small></td><td><div class="s91pm-wrap">${statusBadges(a)}</div></td><td>${e(a.submitted_name||"—")}</td><td>${dlabel(a.inspected_on)}</td><td>${btn(a.can_review?"Review":a.can_submit?"Record PM":a.can_request?"Request permission":"View","event",`data-id="${e(a.id)}"`)}</td></tr>`).join("")}</tbody></table>${!rows.length?'<div class="s91pm-empty">No assigned activities match the selected filters.</div>':""}</div>`;
  }
  function plant(s,p) {
    const r=rollup(s,p), n=stats(r), first=r.find(a=>a.status!=="Approved");
    return header(s,p)+kpis(s,r,false)+`<div class="s91pm-plant-grid"><section class="s91pm-panel"><div class="s91pm-section-head"><div><h2>Equipment-wise progress</h2></div>${pill(plantStatus(r,p),plantTone(plantStatus(r,p)))}</div><div class="s91pm-eq-grid">${s.data.categories.map(c=>`<div class="s91pm-eq"><b>${e(c)}</b>${cell(s,p,c)}${!s.data.covered.includes(c)?'<small>Existing workflow</small>':c.startsWith('4 Pole')?'<small>Four Pole · ACDB · Auxiliary TX</small>':""}</div>`).join("")}</div></section><section class="s91pm-panel"><div class="s91pm-section-head"><div><h2>Sequence control</h2><p>Each activity opens on its scheduled date; reschedule earlier missed work if needed.</p></div></div>${first?`<div class="s91pm-next"><small>FIRST UNRESOLVED ACTIVITY</small><strong>${e(first.equipment_id)}</strong><span>${dlabel(first.date)} · ${e(first.label)}</span>${btn(first.can_submit?"Record PM":first.can_review?"Review PM":"Open activity","event",`data-id="${e(first.id)}"`,true)}</div>`:`<div class="s91pm-empty">${n.total?'All assigned activities approved.':'No assigned activities for this month.'}</div>`}<div class="s91pm-totals"><div><b>${n.locked}</b><small>Locked activities</small></div><div><b>${n.requests}</b><small>Permission requests</small></div><div><b>${n.pending}</b><small>Pending reviews</small></div></div><p class="s91pm-foot">An authorised override unlocks one future activity, not the missed earlier task.</p></section></div>`;
  }
  function calendar(s,p) {
    const all=[...s.activities,...s.legacy].filter(a=>!p||a.plant_id===p.id).sort((a,b)=>a.date.localeCompare(b.date)||a.equipment_id.localeCompare(b.equipment_id));
    const visible=all.filter(a=>matches(a,s)), byDate={}; visible.forEach(a=>(byDate[a.date]??=[]).push(a));
    const first=new Date(s.month+"-01T00:00:00Z"), offset=first.getUTCDay(), days=new Date(Date.UTC(first.getUTCFullYear(),first.getUTCMonth()+1,0)).getUTCDate(), cells=Math.ceil((offset+days)/7)*7;
    const selected=all.find(a=>a.id===s.selected);
    const grid=Array.from({length:cells},(_,i)=>{const day=i-offset+1;if(day<1||day>days)return '<div class="s91pm-day s91pm-outside"></div>';const key=s.month+'-'+String(day).padStart(2,'0');return `<div class="s91pm-day${key===s.data.today?' s91pm-today':''}"><span class="s91pm-daynum">${day}</span>${(byDate[key]||[]).map(a=>`<button type="button" title="${e(a.equipment_id+' · '+a.label)}" class="s91pm-event s91pm-${statusTone(a)}${a.id===s.selected?' s91pm-selected':''}" data-pmx="select" data-id="${e(a.id)}"><b>${a.blocker?'🔒 ':''}${e(a.equipment_id)}</b><small>${e(a.label)}${a.permission==='Granted'?' · Override':a.permission==='Requested'?' · Requested':''}${a.late&&a.label!=='Overdue'?' · Past due':''}</small></button>`).join("")}</div>`;}).join("");
    return header(s,p)+kpis(s,s.activities,false)+`<section class="s91pm-panel"><div class="s91pm-section-head"><div><h2>Maintenance calendar</h2></div><div class="s91pm-head-actions">${btn("‹","prev")}<strong>${e(mlabel(s.month))}</strong>${btn("›","next")}${btn("Today","today")}</div></div>${filters(s,false)}${legend()}<div class="s91pm-cal-layout"><div class="s91pm-cal-scroll"><div class="s91pm-cal-grid">${['SUN','MON','TUE','WED','THU','FRI','SAT'].map(x=>`<div class="s91pm-weekday">${x}</div>`).join("")}${grid}</div></div><aside class="s91pm-detail" aria-label="Selected activity">${selected?detail(s,selected):'<div class="s91pm-empty"><strong>Select an activity</strong><p>View status, checklist and available actions.</p></div>'}</aside></div></section>`;
  }
  /** Not OK findings of a submitted checklist: the PM Assignee raises the ticked ones in one go. */
  function raiseSection(a,raised){
    if(a.source!=='tracking'||!['Pending approval','Approved'].includes(a.status))return '';
    const pending=(a.checklist||[]).filter(c=>c.id&&(c.result==='Not OK'||c.result==='Abnormality')&&!raised[c.id]);
    if(!pending.length)return '';
    if(!a.can_raise_issues)return `<p class="s91pm-foot">${pending.length} Not OK finding${pending.length===1?'':'s'} awaiting review by the plant's PM Assignee, who decides which become site issues.</p>`;
    return `<form class="s91pm-raise" data-pmx-raise-form><b>Raise site issues</b><p>${pending.length} Not OK finding${pending.length===1?'':'s'} not yet raised. Untick any that do not need a ticket; one site issue is raised per ticked item and routed to that equipment's owner.</p>`+
      pending.map(c=>`<label class="s91pm-raise-item"><input type="checkbox" name="item" value="${e(c.id)}" checked><span><b>${e(c.task)}</b>${c.note?`<small>${e(c.note)}</small>`:''}</span></label>`).join('')+
      `<button type="submit" class="s91pm-btn s91pm-primary" data-pmx-raise-btn>${raiseLabel(pending.length)}</button></form>`;
  }
  const raiseLabel=n=>n?`Raise ${n} site issue${n===1?'':'s'}`:'Choose findings to raise';
  function gallery(a){return `<details class="s91pm-gallery" data-pmx-gallery="${e(a.id)}"><summary>View PM Photos (${Number(a.photo_count)||0})</summary><div data-pmx-gallery-content><p>Open to load saved evidence.</p></div></details>`;}
  function checkpointName(a,id){const item=(a?.checklist||[]).find(c=>c.id===id);if(item?.task)return item.task;const index=a?.checklistItemIds?.indexOf(id);return index>=0?a.checks?.[index]||'Historical checkpoint':'Historical checkpoint';}
  function compareCheckpointPhotos(a,b){const slotOrder=(Number(a.slot)||0)-(Number(b.slot)||0);if(slotOrder)return slotOrder;const phaseOrder=phase=>phase==='before'?0:phase==='after'?1:2;return phaseOrder(a.phase)-phaseOrder(b.phase);}
  function withCheckpoint(photo,a){if(!a)return photo;const checkpoint=photo?.checklistItemId?checkpointName(a,photo.checklistItemId):'Not linked';return Object.assign({},photo,{checkpoint,pmEquipment:a.equipment,pmEquipmentId:a.equipment_id,pmDate:a.inspected_on||a.date,pmDateLabel:a.inspected_on?'Inspection date':'Scheduled date'});}
  function photoContext(a,checkpoint){return `<small>Equipment: ${e(a?.equipment||'Unavailable')} · ${e(a?.equipment_id||'Unavailable')}</small><small>Checkpoint: ${e(checkpoint||'Not linked')}</small><small>${a?.inspected_on?'Inspection date':'Scheduled date'}: ${dlabel(a?.inspected_on||a?.date)}</small>`;}
  function galleryRender(node,a){const g=node._pmGallery;const body=node.querySelector('[data-pmx-gallery-content]');if(!g||!body)return;
    const groups=new Map();for(const p of g.items){const key=p.checklistItemId||'';if(!groups.has(key))groups.set(key,[]);groups.get(key).push(p);}
    const cards=(items,checkpoint)=>`<div class="s91pm-gallery-grid">${items.slice().sort(compareCheckpointPhotos).map(p=>`<figure><button type="button" data-pmx-gallery-photo="${e(p.id)}" aria-label="Open ${e(p.phase||'PM')} photo"><img data-photo-src="${e(p.thumbnailUrl)}" width="${Math.max(1,Number(p.width)||480)}" height="${Math.max(1,Number(p.height)||360)}" alt="${e(p.phase||'PM')} evidence" loading="lazy"></button><figcaption><b>${e(p.phase==='before'?'Before':p.phase==='after'?'After':'General evidence')}</b>${photoContext(a,checkpoint)}<small>Uploaded: ${e(p.uploader||'Unknown')} · ${e(p.uploadedAt?new Date(p.uploadedAt).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'}):'')}</small>${p.originalPurgedAt?'<small>Original purged · thumbnail retained</small>':''}${pmPhotoDeleteButton(p,a)}</figcaption></figure>`).join('')}</div>`;
    const sections=[];if(groups.has(''))sections.push(`<h4>General PM Evidence</h4>${cards(groups.get(''))}`);
    for(const [key,items] of groups){if(!key)continue;const title=checkpointName(a,key);sections.push(`<h4>${e(title)}</h4>${cards(items,title)}`);}
    body.innerHTML=sections.join('')+(g.loading?'<p role="status">Loading photos…</p>':g.error?`<p role="alert">${e(g.error)} <button type="button" data-pmx-gallery-retry>Retry</button></p>`:!g.items.length?'<p>No photographs have been uploaded for this PM activity.</p>':g.cursor?'<button type="button" class="s91pm-btn" data-pmx-gallery-more>Load more photos</button>':'');
    global.Solar91PhotoEvidence?.watch(body);
  }
  async function loadGallery(node,a,reset=false){if(!node.isConnected)return;let g=node._pmGallery;if(reset||!g)g=node._pmGallery={items:[],cursor:null,loading:false,error:''};if(g.loading)return;g.loading=true;g.error='';galleryRender(node,a);try{const result=await api().request('/api/photos?link=pm&link_id='+encodeURIComponent(a.id)+'&window=all&meta=false&limit=24'+(g.cursor?'&cursor='+encodeURIComponent(g.cursor):''));if(node._pmGallery!==g||!node.isConnected)return;const seen=new Set(g.items.map(p=>p.id));g.items.push(...(result.items||[]).filter(p=>!seen.has(p.id)));g.cursor=result.has_more?result.next_cursor:null;}catch(err){g.error=err?.message||'Photos could not be loaded.';}finally{g.loading=false;if(node._pmGallery===g&&node.isConnected)galleryRender(node,a);}}
  // A photo already assigned to a checkpoint of this PM record is saved evidence: no Remove button.
  // Only photos not yet assigned (same test the "General PM Evidence" list uses) can be removed.
  function pmPhotoLinked(photo,activity){const id=photo?.checklistItemId;if(!id)return false;return (activity?.checklist||[]).some(c=>c?.id===id)||(activity?.checklistItemIds||[]).includes(id);}
  function pmPhotoDeleteButton(photo,activity){return photo.canDelete&&!pmPhotoLinked(photo,activity)?`<button type="button" class="s91pm-btn s91pm-outline" data-pmx-delete-photo="${e(photo.id)}" data-activity-id="${e(activity.id)}">Remove photo</button>`:'';}
  function recordedPhotoCards(items,checkpoint,a){return `<div class="s91pm-inline-photos">${items.map(p=>`<figure><button type="button" data-pmx-recorded-photo="${e(p.id)}" aria-label="Open ${e(p.phase||'General evidence')} photo"><img data-photo-src="${e(p.thumbnailUrl)}" alt="${e(p.phase||'General evidence')} photo" loading="lazy"></button><figcaption><b>${e(p.phase==='before'?'Before':p.phase==='after'?'After':'General evidence')}</b>${photoContext(a,checkpoint)}<small>Uploaded: ${e(p.uploader||'Unknown')}${p.uploadedAt?' · '+e(stamp(p.uploadedAt)||dlabel(p.uploadedAt)):''}</small>${p.originalPurgedAt?'<small>Thumbnail retained</small>':''}${pmPhotoDeleteButton(p,a)}</figcaption></figure>`).join('')}</div>`;}
  function recordedUnassignedPhotoCards(items,a,allowAssign){
    if(!allowAssign)return recordedPhotoCards(items,null,a);
    const choices=(a.checklist||[]).map((c,i)=>{const id=c.id||a.checklistItemIds?.[i]||'';return id?`<option value="${e(id)}">${i+1}. ${e(c.task)}</option>`:'';}).join('');
    return `<div class="s91pm-inline-photos s91pm-unassigned-photos">${items.map(p=>`<figure><button type="button" data-pmx-recorded-photo="${e(p.id)}" aria-label="Open unassigned PM photo"><img data-photo-src="${e(p.thumbnailUrl)}" alt="Unassigned PM evidence" loading="lazy"></button><figcaption><b>${e(p.phase==='before'?'Before':p.phase==='after'?'After':'General evidence')} · Unassigned checkpoint</b>${photoContext(a,null)}<small>Uploaded: ${e(p.uploader||'Unknown')}${p.uploadedAt?' · '+e(stamp(p.uploadedAt)||dlabel(p.uploadedAt)):''}</small>${p.description?`<small>${e(p.description)}</small>`:''}<label class="s91pm-photo-link-label">Assign to checkpoint<select data-pmx-assign-checkpoint><option value="">Choose checkpoint…</option>${choices}</select></label><label class="s91pm-photo-link-label">Stage<select data-pmx-assign-phase><option value="">No stage</option><option value="before">Before</option><option value="after">After</option></select></label><button type="button" class="s91pm-btn s91pm-outline" data-pmx-assign-photo="${e(p.id)}" disabled>Assign photo</button>${pmPhotoDeleteButton(p,a)}</figcaption></figure>`).join('')}</div>`;
  }
  function renderRecordedPhotos(node){
    const items=node._photos||[],activity=node._activity||{},stage=node._stageFilter||'all';
    const visible=items.filter(p=>stage==='all'||p.phase===stage);
    const points=Array.from(node.querySelectorAll('[data-pmx-point]'));
    const ids=new Set(points.map(p=>p.dataset.pmxPoint).filter(Boolean));
    for(const point of points){
      const id=point.dataset.pmxPoint,title=checkpointName(activity,id);
      const photos=visible.filter(p=>p.checklistItemId===id);
      const target=point.querySelector('[data-pmx-point-photos]')||point;
      target.innerHTML=photos.length
        ?recordedPhotoCards(photos.slice().sort(compareCheckpointPhotos),title,activity)
        :node._cursor?`<small class="s91pm-no-point-photo">Load more photos to find ${e(stage==='all'?'evidence':stage+' evidence')} for ${e(title)}</small>`
          :`<small class="s91pm-no-point-photo">No ${e(stage==='all'?'checkpoint photo':stage+' photo')} recorded for ${e(title)}</small>`;
    }
    const unlinked=visible.filter(p=>!p.checklistItemId||!ids.has(p.checklistItemId));
    const general=node.querySelector('[data-pmx-general-evidence]');
    if(general)general.innerHTML=unlinked.length
      ?`<h4>General PM Evidence · ${unlinked.length} ${stage==='all'?'unassigned':stage+' unassigned'}</h4><p class="s91pm-general-evidence-note">These older photos are not linked to a checklist point. Select the correct checkpoint for each photo; no automatic matching is assumed.</p>${recordedUnassignedPhotoCards(unlinked,activity,node.dataset.pmxAllowPhotoLink==='true')}`
      :stage==='all'?'':`<p class="s91pm-general-evidence-note">No general ${e(stage)} photos.</p>`;
  }
  async function loadRecordedPhotos(node){
    if(!node?.isConnected||node._loadingPhotos)return;
    node._loadingPhotos=true; const status=node.querySelector('[data-pmx-photo-status]');if(status)status.textContent='Loading checklist photographs…';
    try {const result=await api().request('/api/photos?link=pm&link_id='+encodeURIComponent(node.dataset.pmxRecordedPhotos)+'&window=all&meta=false&limit=24'+(node._cursor?'&cursor='+encodeURIComponent(node._cursor):''));if(!node.isConnected)return;
      const items=node._photos||(node._photos=[]),seen=new Set(items.map(p=>String(p.id)));for(const p of result.items||[])if(!seen.has(String(p.id))){items.push(p);seen.add(String(p.id));}
      node._cursor=result.has_more?result.next_cursor:null;
      renderRecordedPhotos(node);
      if(status){const linked=items.filter(p=>p.checklistItemId).length,unlinked=items.length-linked;status.innerHTML=items.length?`${items.length} saved photo${items.length===1?'':'s'} · ${linked} linked to checkpoints · ${unlinked} unassigned${node._cursor?' · <button type="button" class="s91pm-btn" data-pmx-recorded-more>Load more</button>':''}`:'No saved photographs for this activity.';}
      global.Solar91PhotoEvidence?.watch(node);
    }catch(err){if(node.isConnected&&status)status.innerHTML=`${e(err?.message||'Photos could not be loaded.')} <button type="button" class="s91pm-btn" data-pmx-recorded-more>Retry</button>`;}finally{node._loadingPhotos=false;}
  }
  function recordedChecklistSummary(a){
    const count=(a.checklist||[]).length;
    return `<section class="s91pm-recorded-summary"><div><h3>Recorded checklist</h3><p>${e(a.submitted_name||'')} · ${dlabel(a.inspected_on)}</p></div><button type="button" class="s91pm-btn s91pm-outline" data-pmx="open-recorded" data-id="${e(a.id)}">View checklist &amp; photos (${count})</button></section>`;
  }
  function recordedOverlay(s){
    const a=s.recordedOpen&&s.activities.find(x=>x.id===s.recordedOpen);
    if(!a||!a.checklist?.some(c=>c.result))return '';
    const raised=a.raised_issues||{};
    const points=a.checklist.map((c,i)=>{const id=c.id||a.checklistItemIds?.[i]||'';const ticket=raised[id]?`<button type="button" class="s91pm-ticket" data-pmx="open-ticket" data-ticket="${e(raised[id])}" data-plant-id="${e(a.plant_id)}" title="Open site issue ${e(raised[id])}">${e(raised[id])}</button>`:'';return `<article class="s91pm-recorded-point"><div class="s91pm-recorded-point-head"><div><b>${i+1}. ${e(c.task)}</b><span class="s91pm-wrap">${pill(c.result,c.result==='OK'?'green':c.result==='N/A'?'neutral':'red')}${ticket}</span></div></div>${c.note?`<p>${e(c.note)}</p>`:''}${c.measurements?.length?`<ul class="s91pm-reading-list">${c.measurements.map(m=>`<li>${e(m.context?m.context+': ':'')}${e(m.value)} ${e(m.unit)}</li>`).join('')}</ul>`:''}<div class="s91pm-point-photos" data-pmx-point="${e(id)}"><div data-pmx-point-photos></div></div></article>`;}).join('');
    const canAssignPhoto = ["O&M Head", "Assignee", "Site Engineer"].includes(s.data?.role);
    const canSupplement = ["O&M Head", "Assignee"].includes(s.data?.role);
    const supplementControls = canSupplement
      ? '<button type="button" class="s91pm-btn s91pm-outline" data-pmx-supplement="camera" data-activity-id="'+e(a.id)+'" data-plant-id="'+e(a.plant_id)+'">Take Photo</button>' +
        '<button type="button" class="s91pm-btn s91pm-primary" data-pmx-supplement="gallery" data-activity-id="'+e(a.id)+'" data-plant-id="'+e(a.plant_id)+'">Add Photos</button>'
      : '';
    return `<div class="s91pm-modal s91pm-recorded-modal"><section class="s91pm-modal-card s91pm-recorded-card" role="dialog" aria-modal="true" aria-labelledby="s91pm-recorded-title"><header class="s91pm-modal-head"><div><small class="s91pm-eyebrow">RECORDED PM</small><h2 id="s91pm-recorded-title">${e(a.equipment_id)} · Recorded checklist</h2><p>${e(a.equipment)} · ${dlabel(a.date)} · ${e(a.submitted_name||'Unknown engineer')} · ${dlabel(a.inspected_on)}</p></div><button type="button" class="s91pm-modal-x" data-pmx="close-recorded" aria-label="Close recorded checklist">×</button></header><div class="s91pm-modal-body s91pm-recorded-body"><div class="s91pm-recorded-meta"><strong>${a.checklist.length} checkpoints recorded</strong><span data-pmx-photo-count="${e(a.id)}">${Number(a.photo_count)||0} saved photos</span><label>Photo stage<select data-pmx-recorded-stage><option value="all">All</option><option value="before">Before</option><option value="after">After</option></select></label></div><section class="s91pm-recorded-list" data-pmx-recorded-photos="${e(a.id)}" data-pmx-allow-photo-link="${canAssignPhoto ? 'true' : 'false'}"><div class="s91pm-recorded-photo-status" data-pmx-photo-status role="status">Loading saved photographs…</div>${points}<section class="s91pm-general-evidence" data-pmx-general-evidence></section></section>${a.remarks?`<p class="s91pm-recorded-remarks"><b>Remarks:</b> ${e(a.remarks)}</p>`:''}</div><footer class="s91pm-modal-foot"><div class="s91pm-wrap">${supplementControls}<button type="button" class="s91pm-btn s91pm-primary" data-pmx="close-recorded">Close</button></div></footer></section></div>`;
  }
  function detail(s,a) {
    let h=`<div class="s91pm-detail-head"><small class="s91pm-eyebrow">${a.source==='tracking'?'ASSIGNED ACTIVITY':'EXISTING RECORD'}</small><h2>${e(a.equipment_id)}</h2><p>${e(a.equipment)} · ${dlabel(a.date)}</p><div class="s91pm-wrap">${statusBadges(a)}</div></div>`;
    if(a.source!=="tracking")return h+`<p>${a.source==='plan'?(a.label==='Not assigned'?'This plan marker needs an explicit assignment before a checklist can be recorded.':'No Monthly checklist is available for this equipment. Existing workflow retained.'):'Existing PM work order. Its original workflow and history are unchanged.'}</p><p><b>Reference:</b> ${e(a.reference||'—')}</p><p><b>Stored status:</b> ${e(a.raw?.status||'—')}</p>${a.raw?.assignee?`<p><b>Assignee:</b> ${e(a.raw.assignee)}</p>`:''}${a.raw?.completedOn?`<p><b>Completed on:</b> ${dlabel(a.raw.completedOn)}</p>`:''}`;
    if(a.blocker) h+=`<div class="s91pm-callout"><b>Earlier activity is unfinished</b><p>${e(a.blocker.equipment_id)} · ${dlabel(a.blocker.date)}. ${s.data?.role==='O&M Head'?'Use Manage PM schedule to authorize selected activities without changing their dates or approving the earlier activity.':'Approval or specific permission is required before recording this activity.'}</p></div>`;
    if(a.permission_reason)h+=`<div class="s91pm-note"><b>Permission ${e(a.permission.toLowerCase())}</b><p>${e(a.permission_reason)}</p><small>${e(a.requested_name||'')} · ${dlabel(a.requested_at)}</small>${a.authorisation_note?`<p>${e(a.authorisation_note)}</p><small>${e(a.authorised_name||'')} · ${dlabel(a.authorised_at)}</small>`:''}</div>`;
    if(a.review_note)h+=`<div class="s91pm-note"><b>Review note</b><p>${e(a.review_note)}</p><small>${e(a.reviewed_name||'')} · ${dlabel(a.reviewed_at)}</small></div>`;
    if(a.equipment==='GSS VCB & Kiosk'||a.equipment==='GSS Switchyard')h+='<div class="s91pm-note"><b>GSS side only</b><p>Record authorised inspections or verified utility-maintenance records. Do not operate utility-owned equipment without authorisation.</p></div>';
    const raised=a.raised_issues||{};
    if(a.checklist?.some(c=>c.result))h+=recordedChecklistSummary(a)+`${a.remarks?`<p><b>Remarks:</b> ${e(a.remarks)}</p>`:''}`;
    h+=(a.checklist?.some(c=>c.result)?"":gallery(a))+raiseSection(a,raised);
    if(a.can_capture_rectification){const faults=(a.checklist||[]).filter(c=>c.result==='Not OK'&&phaseComplete(a,c.id,'before'));if(faults.length)h+=`<form data-pmx-rectification><h3>Rectification evidence</h3><p>Capture After photos only after rectification; they do not change the inspection result.</p>${faults.map(c=>`<div class="s91pm-note"><b>${e(c.task)}</b><div class="s91pm-photo-phase"><strong>After photos</strong><div class="s91pm-check-photos">${PM_SLOT_LIST.map(slot=>{const photo=pointSlot(a,c.id,'after',slot);return `<div class="s91pm-photo-slot"><small>${photo?'Captured':'Awaiting rectification'}</small><button type="button" class="s91pm-btn" data-pmx-photo-btn data-activity-id="${e(a.id)}" data-plant-id="${e(a.plant_id)}" data-item-id="${e(c.id)}" data-phase="after" data-slot="${slot}" aria-label="${photo?'View':'Add'} after photo ${slot}">${photo?'View':'Add'} ${slot}</button>${photo?.photo_id?`<button type="button" class="s91pm-btn s91pm-outline" data-pmx-retake data-activity-id="${e(a.id)}" data-plant-id="${e(a.plant_id)}" data-item-id="${e(c.id)}" data-phase="after" data-slot="${slot}">Retake After ${slot}</button>`:''}</div>`;}).join('')}</div></div></div>`).join('')}</form>`;}
    if(a.equipment==='4 Pole + ACDB')h+='<p class="s91pm-foot">Four Pole structure and ACDB panel checks.</p>';
    // Record PM only, and only for somebody who may actually record it. Recorded checklists are
    // available through "View checklist & photos".
    if(a.can_submit)h+=btn("Record PM","record","",true);
    if(s.data?.role==='O&M Head'&&a.can_approve_returned)h+=`<section class="s91pm-note"><b>Change the return decision</b><p>This approves the existing submission as-is; it does not change the checklist or its evidence.</p><form data-pmx-action-form><label>Reason for approving this returned activity<textarea name="reason" rows="3" maxlength="4000" required placeholder="Explain why the returned submission is being approved as-is."></textarea></label><button class="s91pm-btn s91pm-primary" name="action" value="approve_returned">Approve returned activity as-is</button></form></section>`;
    else if(a.can_request||a.can_grant&&a.permission==='Requested'||a.can_review){h+=`<form data-pmx-action-form><label>${a.can_request?'Reason for permission':a.can_grant?'Authorisation / denial reason':'Review note (required if returning)'}<textarea name="reason" rows="3" maxlength="4000" ${a.can_review?'':'required'} placeholder="Enter reason"></textarea></label><div class="s91pm-wrap">${a.can_request?`<button class="s91pm-btn s91pm-primary" name="action" value="request">Request permission</button>`:a.can_grant?`<button class="s91pm-btn s91pm-primary" name="action" value="grant">Grant permission</button><button class="s91pm-btn" name="action" value="deny">Deny</button>`:`<button class="s91pm-btn s91pm-primary" name="action" value="approve">Approve PM</button><button class="s91pm-btn s91pm-danger" name="action" value="return">Return for correction</button>`}</div></form>`;}
    if(a.status==='Approved')h+=`<div class="s91pm-note"><b>Approved by ${e(a.reviewed_name||'O&M Head')}</b><p>${dlabel(a.reviewed_at)}</p></div>`;
    // Taking back an approval given by mistake. It is deliberately not a one-click control: a
    // reason is required, the same as returning a checklist, and it is the written record of why
    // a completed activity went back into the queue. Nothing recorded is touched.
    if(a.can_unapprove)h+=`<section class="s91pm-note"><b>Approved by mistake?</b><p>Un-approving puts this activity back in the approval queue. The checklist, its readings and every photograph stay exactly as recorded.</p><form data-pmx-action-form><label>Reason for withdrawing this approval<textarea name="reason" rows="3" maxlength="4000" required placeholder="Explain why this approval is being withdrawn."></textarea></label><button class="s91pm-btn s91pm-danger" name="action" value="unapprove">Un-approve PM</button></form></section>`;
    if(a.status==='Pending approval'&&!a.can_review)h+='<p class="s91pm-foot">Awaiting O&M Head or the plant PM Assignee approval. This activity has not yet been counted as completed.</p>';
    return h;
  }
  const pmGuidanceCache=new Map(), pmGuidancePending=new Map();
  function pmGuidance(equipment){
    if(pmGuidanceCache.has(equipment))return Promise.resolve(pmGuidanceCache.get(equipment));
    if(pmGuidancePending.has(equipment))return pmGuidancePending.get(equipment);
    const request=api().request('/api/pm-plan/tracking/guidance/'+encodeURIComponent(equipment)).then(data=>{
      const items=data?.items||{};pmGuidanceCache.set(equipment,items);return items;
    }).finally(()=>pmGuidancePending.delete(equipment));
    pmGuidancePending.set(equipment,request);return request;
  }
  const measurementUnits=['V','kV','A','mA','°C','Ω','mΩ','MΩ','s','count'];
  function measurementFields(i,measurements){
    return Array.from({length:6},(_,j)=>{const m=measurements?.[j]||{};return `<div class="s91pm-measure-row"><label>Value ${j+1}<input type="number" step="any" inputmode="decimal" name="mv${i}_${j}" value="${e(m.value??'')}"></label><label>Unit<select name="mu${i}_${j}">${option('','Select unit',m.unit||'')}${measurementUnits.map(u=>option(u,u,m.unit||'')).join('')}</select></label><label>Context (optional)<input name="mc${i}_${j}" maxlength="80" value="${e(m.context||'')}" placeholder="e.g. L1 or string 2"></label></div>`;}).join('');
  }
  function inspectionExtras(a,task,i,prev){
    const measurements=prev.measurements||[];
    return `<details class="s91pm-guidance" data-pmx-guide="${i}"><summary>Inspection guidance</summary><div class="s91pm-guide-content" aria-live="polite">Expand to load guidance.</div></details><details class="s91pm-measurements" data-pmx-measure="${i}"><summary>Optional measured values${measurements.length?' · '+measurements.length+' recorded':''}</summary><div class="s91pm-measure-fields">${measurements.length?measurementFields(i,measurements):''}</div></details>`;
  }
  function showGuidance(details,items,task){
    const box=details.querySelector('.s91pm-guide-content'),g=Object.prototype.hasOwnProperty.call(items,task)?items[task]:null;
    if(!box)return;
    if(!g){box.textContent='Retained existing check. Follow the approved site procedure and OEM limits; no additional workbook guidance was supplied.';return;}
    box.innerHTML=`<p class="s91pm-guide-source">Workbook reference · ${e(g.source_sheet)} · item ${e(g.source_item)}. Not an approved work instruction. Verify OEM limits, site procedures and authorisation; never carry out intrusive work without isolation, PTW and LOTO.</p>${[['Workbook description',g.description],['Parameters to check',g.parameters],['Signs of abnormalities',g.abnormalities],['Corrective action guidance',g.corrective_actions]].map(([label,value])=>`<p><strong>${e(label)}</strong><br>${e(value||'Not specified')}</p>`).join('')}`;
  }
  function refreshPhotoEvidence(form,a,s){
    if(!form)return;
    const draft=s.photoDrafts?.get(a.id)||[];
    const retry=s.photoPending?.get(a.id);
    const ready=requiredPhotosComplete(a,form),pending=!!retry;
    form.querySelectorAll('[data-pmx-photo-btn][data-item-id]').forEach(b=>{
      const photo=pointSlot(a,b.dataset.itemId,b.dataset.phase,b.dataset.slot);
      const retryHere=pending&&retry.itemId===b.dataset.itemId&&Number(retry.slot)===Number(b.dataset.slot);
      const waitingForBefore=b.dataset.phase==='after'&&!phaseComplete(a,b.dataset.itemId,'before')&&!photo&&!photosWaived(a);
      const notOkAfter=form.matches('[data-pmx-submit-form]')&&b.dataset.phase==='after'&&
        b.closest('[data-pmx-check]')?.querySelector('select')?.value==='Not OK';
      b.disabled=!!s.photoBusy||(pending&&!retryHere)||(waitingForBefore&&!photo)||(notOkAfter&&!photo);
      b.title=notOkAfter&&!photo?'Capture After photos only after rectification.':
        waitingForBefore&&!photo?(PM_SLOTS===1?'Capture the Before photo first':`Capture all ${PM_SLOTS} Before photos first`):'';
      // The slot number alone on the face of the button; the phase heading above the grid says
      // Before or After, and aria-label keeps the full wording for anyone who cannot see it.
      const act=retryHere?'Retry':photo?'View':'Add';
      b.textContent=notOkAfter&&!photo?'After rectification':
        waitingForBefore&&!photo?'Before photo first':act+(PM_SLOTS>1?' '+b.dataset.slot:'');
      b.setAttribute('aria-label',act+' '+b.dataset.phase+' photo'+(PM_SLOTS>1?' '+b.dataset.slot:''));
      const wrap=b.closest('.s91pm-photo-slot');
      if(wrap){
        const group=wrap.closest('details');
        if(photo&&b.dataset.phase==='before'&&group)group.open=true;
        const takenAt=photo&&stamp(photo.at);
        wrap.querySelector('[data-pmx-slot-state]').textContent=(b.dataset.phase==='before'?'Before':'After')+' photo · '+(retryHere?(s.photoUploading?'Uploading':'Failed'):photo?(takenAt?'Captured '+takenAt:'Captured'):'Not captured');
        let retake=wrap.querySelector('[data-pmx-retake]');
        if(photo?.photo_id&&!retake){
          retake=b.cloneNode(true);retake.removeAttribute('data-pmx-photo-btn');
          retake.setAttribute('data-pmx-retake','');retake.textContent='Retake '+b.dataset.phase;wrap.append(retake);
        }
        if(retake)retake.disabled=!!s.photoBusy||!!pending||(b.dataset.phase==='after'&&!phaseComplete(a,b.dataset.itemId,'before'))||notOkAfter;
        const pick=wrap.querySelector('[data-pmx-photo-pick]');
        if(pick){
          pick.disabled=!!s.photoBusy||!!pending||(waitingForBefore&&!photo)||(notOkAfter&&!photo);
          pick.textContent=(photo?'Replace':'Choose')+' from gallery';
          pick.setAttribute('aria-label','Choose '+b.dataset.phase+' photo'+(PM_SLOTS>1?' '+b.dataset.slot:'')+' from gallery or files');
        }
        const phaseCountLabel=wrap.closest('[data-pmx-photo-phase]')?.querySelector('[data-pmx-phase-count]');
        if(phaseCountLabel)phaseCountLabel.textContent=phaseCount(a,b.dataset.itemId,b.dataset.phase)+'/'+PM_SLOTS;
      }
    });
    const stats=photoEvidenceStats(a,form);
    const progress=form.querySelector('[data-pmx-photo-progress]');
    if(progress){
      progress.textContent=s.photoProgress||(!a.checklistItemIds?.length
        ?'Checkpoint photo assignments are unavailable. Refresh before submitting.'
        :photosWaived(a)
          ?'Checkpoint photos are waived for this PM date. Missing photos will be recorded in the audit log.'
        :stats.required===0
          ?'No checkpoint photos are required for this record.'
          :`${stats.captured}/${stats.required} required checkpoint photos captured.`+
            (ready?'':' Capture the remaining photos to submit.'));
      progress.classList.toggle('is-complete',ready&&!s.photoProgress);
    }
    const submit=form.querySelector('[type="submit"]');
    if(submit)submit.disabled=!ready||!!s.photoBusy||!!pending||draft.length>0;
    form.querySelectorAll('[data-pmx-point]').forEach(group=>{
      const id=group.dataset.pmxPoint,label=group.querySelector('[data-pmx-point-count]');
      if(label)label.textContent=`${phaseCount(a,id,'before')}/${PM_SLOTS} Before · ${phaseCount(a,id,'after')}/${PM_SLOTS} After`;
    });
  }
  function pointSlot(a,id,phase,slot){return (a.photo_slots||[]).find(p=>p.item_id===id&&p.phase===phase&&Number(p.slot)===Number(slot));}
  // Before/After photos per PM checkpoint. Must match PM_CHECKPOINT_SLOTS
  // in app/photos/router.py, which enforces it server-side, and must not exceed the highest PM
  // slot the site_photos_slot_check constraint permits. Slot 1 is the new PM rule.
  // ONE: a checkpoint takes one Before and one After photograph. Photos in historical slots
  // 2-3 remain in the recorded-PM gallery and are never hidden or deleted.
  const PM_SLOTS=1, PM_SLOT_LIST=Array.from({length:PM_SLOTS},(_,i)=>i+1);
  function phaseCount(a,id,phase){return PM_SLOT_LIST.filter(slot=>pointSlot(a,id,phase,slot)).length;}
  function phaseComplete(a,id,phase){return phaseCount(a,id,phase)>=PM_SLOTS;}
  /* The O&M Head may waive checkpoint photos for a range of PM dates (Manage PM schedule →
     "Allow PM records without checkpoint photos"). The server then accepts an After photo with
     no Before photo and a submission with neither, so the screen must stop blocking them too:
     a waiver that the engineer cannot act on is not a waiver. */
  function photosWaived(a){return !!a?.photo_waiver;}
  function photoEvidenceStats(a,form){
    let captured=0,required=0;
    (a.checklistItemIds||[]).forEach((id,index)=>{
      const saved=a.checklist?.find(c=>c.id===id)||a.checklist?.find(c=>c.task===a.checks?.[index]);
      const result=form?.querySelector(`[name="result${index}"]`)?.value||saved?.result||'';
      if(result==='N/A')return;
      ['before',...(result==='OK'?['after']:[])].forEach(phase=>PM_SLOT_LIST.forEach(slot=>{
        required++;
        if(pointSlot(a,id,phase,slot))captured++;
      }));
    });
    return {captured,required};
  }
  function requiredPhotosComplete(a,form){
    if(photosWaived(a))return true;
    const stats=photoEvidenceStats(a,form);
    return !!a.checklistItemIds?.length&&stats.captured===stats.required;
  }
  function checkpointButtons(a,i,preview,canPick){
    const id=a.checklistItemIds?.[i];
    if(!id)return '';
    if(preview)return `<div class="s91pm-point-evidence" data-pmx-point="${e(id)}"></div>`;
    const hasBefore=phaseCount(a,id,'before')>0;
    const savedResult=a.checklist?.find(c=>c.id===id)?.result;
    const phases=['before','after'].map(phase=>{
      const required=phase==='before'?'OK / Not OK':'OK';
      const photos=PM_SLOT_LIST.map(slot=>{
        const photo=pointSlot(a,id,phase,slot);
        const waits=phase==='after'&&!phaseComplete(a,id,'before')&&!photo&&!photosWaived(a);
        const notOkAfter=phase==='after'&&savedResult==='Not OK'&&!photo;
        const taken=photo&&stamp(photo.at);
        const blocked=waits||notOkAfter;
        // The gallery/file picker is the same add-or-replace action as the camera button beside
        // it, just sourced from the device's own photo library or files instead of a live
        // capture -- same checkpoint, same slot, same disabled/blocked rule, same upload path.
        const pickBtn=canPick?`<button type="button" class="s91pm-btn s91pm-outline" data-pmx-photo-pick data-activity-id="${e(a.id)}" data-plant-id="${e(a.plant_id)}" data-item-id="${e(id)}" data-phase="${phase}" data-slot="${slot}" aria-label="Choose ${phase} photo${PM_SLOTS>1?' '+slot:''} from gallery or files"${blocked?' disabled':''}>${photo?'Replace':'Choose'} from gallery</button>`:'';
        return `<div class="s91pm-photo-slot"><small data-pmx-slot-state>${phase==='before'?'Before':'After'} photo · ${photo?(taken?'Captured '+e(taken):'Captured'):'Not captured'}</small><button type="button" class="s91pm-btn s91pm-outline" data-pmx-photo-btn data-activity-id="${e(a.id)}" data-plant-id="${e(a.plant_id)}" data-item-id="${e(id)}" data-phase="${phase}" data-slot="${slot}" aria-label="${photo?'View':'Add'} ${phase} photo${PM_SLOTS>1?' '+slot:''}"${blocked?' disabled title="'+(notOkAfter?'Capture After photos only after rectification.':(PM_SLOTS===1?'Capture the Before photo first':`Capture all ${PM_SLOTS} Before photos first`))+'"':''}>${waits?'Before photo first':notOkAfter?'After rectification':`${photo?'View':'Add'}${PM_SLOTS>1?' '+slot:''}`}</button>${pickBtn}${photo?.photo_id?`<button type="button" class="s91pm-btn s91pm-outline" data-pmx-retake data-activity-id="${e(a.id)}" data-plant-id="${e(a.plant_id)}" data-item-id="${e(id)}" data-phase="${phase}" data-slot="${slot}"${phase==='after'&&!phaseComplete(a,id,'before')&&!photosWaived(a)?` disabled title="${PM_SLOTS===1?'Capture the Before photo first':`Capture all ${PM_SLOTS} Before photos first`}"`:''}>Retake ${phase}</button>`:''}</div>`;
      }).join('');
      return `<div class="s91pm-photo-phase" data-pmx-photo-phase><strong>${phase==='before'?'Before':'After'} ${PM_SLOTS===1?'photo':'photos'} · <span data-pmx-phase-count>${phaseCount(a,id,phase)}/${PM_SLOTS}</span> · required for ${required}</strong><div class="s91pm-photo-grid">${photos}</div></div>`;
    }).join('');
    return `<details class="s91pm-point-controls" data-pmx-point="${e(id)}" ${hasBefore||savedResult==='Not OK'?'open':''}><summary>Checkpoint photos <span data-pmx-point-count>${phaseCount(a,id,'before')}/${PM_SLOTS} Before · ${phaseCount(a,id,'after')}/${PM_SLOTS} After</span></summary><div class="s91pm-check-photos">${phases}</div></details>`;
  }
  function updateChecklistProgress(form,a,s){const fields=[...form.querySelectorAll('[data-pmx-check]')],counts={OK:0,'Not OK':0};let answered=0;for(const f of fields){const result=f.querySelector('select'),note=f.querySelector('textarea'),value=result.value;const needs=value==='Not OK';note.required=needs;note.placeholder=needs?'Describe the actual abnormality (required)':'Observation (optional)';const previous=f.dataset.result;f.dataset.result=value||'pending';if(previous!==value&&value==='Not OK'){const photos=f.querySelector('.s91pm-point-controls');if(photos)photos.open=true;}if(Object.prototype.hasOwnProperty.call(counts,value)&&(!needs||note.value.trim())){counts[value]++;answered++;}}const bar=form.querySelector('[data-pmx-check-progress]');if(bar){bar.querySelector('strong').textContent=`${answered} / ${fields.length} checkpoints completed`;bar.querySelector('progress').max=fields.length||1;bar.querySelector('progress').value=answered;bar.querySelector('small').textContent=`OK ${counts.OK} · Not OK ${counts['Not OK']} · Remaining ${fields.length-answered}`;}if(a&&s)refreshPhotoEvidence(form,a,s);}
  function checkForm(s,a) {
    let section="";
    const preview=!a.can_submit;
    const autoApproval=["Assignee","O&M Head"].includes(s.data.role);
    const submitLabel=autoApproval?"Record and approve PM":"Submit for approval";
    // Gallery/file upload is additive and role-gated: only an Assignee gets it, so a Site
    // Engineer keeps exactly the existing camera-only capture experience.
    const canPick=s.data?.role==='Assignee';
    const checks=a.checks.map((c,i)=>{const prev=a.checklist?.find(x=>x.task===c)||{};const parts=c.split(" — ");const group=parts.length>1?parts[0]:"";const label=group?parts.slice(1).join(" — "):c;const heading=group&&group!==section?`<h3 class="s91pm-check-group">${e(group)}</h3>`:"";section=group;return `${heading}<fieldset data-pmx-check data-result="${e(prev.result||'pending')}"><legend>${i+1}. ${e(label)}</legend><select name="result${i}" required aria-label="Result ${i+1}">${option("","Select result",prev.result||"")}${['OK','Not OK'].concat(prev.result==='N/A'?['N/A']:[]).map(x=>option(x,x,prev.result||"")).join('')}</select><textarea rows="2" maxlength="2000" name="note${i}" placeholder="Observation (required unless OK)" aria-label="Observation ${i+1}">${e(prev.note||'')}</textarea>${inspectionExtras(a,c,i,prev)}${checkpointButtons(a,i,preview,canPick)}</fieldset>`;}).join('');
    const photosUnfinished=s.photoBusy||s.photoPending?.has(a.id)||s.photoDrafts?.get(a.id)?.length;
    return `<form class="s91pm-modal-form" data-pmx-submit-form${preview?' data-pmx-preview':' data-draft="pm-checklist:'+e(a.id)+'"'}><div class="s91pm-modal-body">${preview?`<div class="s91pm-callout"><b>Preview only — nothing is saved</b><p>This checklist is not open to you for recording${a.date>s.data.today?' until '+dlabel(a.date):''}. You can read and walk through it; no entry is created and no approval is requested.</p></div>`:''}<div class="s91pm-note"><b>Safety and applicability</b><p>Use approved OEM limits, authorised personnel and applicable isolation/permit-to-work procedures. Leave incomplete or deferred work unsubmitted. Not OK results are sent to the plant's PM Assignee, who reviews this record and raises the site issues; OK raises none.</p></div><div class="s91pm-check-progress" data-pmx-check-progress role="status"><strong>0 / ${a.checks.length} checkpoints completed</strong><progress max="${a.checks.length||1}" value="0"></progress><small></small></div>${preview?"":'<p class="s91pm-photo-progress" data-pmx-photo-progress role="status"></p>'}${preview?"":gallery(a)}<label>Inspection date<input name="inspected_on" type="date" min="${e(a.date)}" max="${e(s.data.today)}" value="${e(a.inspected_on||s.data.today)}" required></label>${preview?`<section class="s91pm-results" data-pmx-recorded-photos="${e(a.id)}"><div data-pmx-photo-status role="status">Loading saved photographs…</div>${checks}<section data-pmx-general-evidence></section></section>`:checks}<label>General remarks<textarea name="reason" maxlength="4000" rows="3">${e(a.remarks||'')}</textarea></label></div><footer class="s91pm-modal-foot"><div class="s91pm-wrap">${preview?"":`<button class="s91pm-btn s91pm-primary" type="submit"${preview?' disabled title="Preview only: this activity is not open to you for recording"':!requiredPhotosComplete(a)||photosUnfinished?' disabled title="Capture all required checkpoint photos before submitting"':''}>${submitLabel}</button>`}${btn(preview?"Close preview":"Cancel","cancel-record")}</div><p class="s91pm-foot">${preview?'Preview only: the entry is not stored and no approval is requested.':autoApproval?'This record is approved on submission. Your identity and submission time are captured automatically. Photos upload separately; wait for confirmation and complete every required checkpoint photo set before submitting.':'Site Engineer submissions await O&M Head or the plant PM Assignee approval. Your identity and submission time are captured automatically. Photos upload separately; complete every required checkpoint photo set before submitting.'}</p></footer></form>`;
  }
  /**
   * The checklist as an overlay box, not a column that grows down the page. One per page, over
   * whichever view is open, closed by its × button, the backdrop or Escape. The form inside is
   * the same one as before, so the preview guard and the submit path are unchanged.
   */
  function formOverlay(s,p) {
    if(s.form!=='submit')return "";
    const a=s.activities.find(x=>x.id===s.selected);
    if(!a||a.source!=='tracking'||!a.checks?.length)return "";
    const preview=!a.can_submit, plant=p||s.data.plants.find(x=>x.id===a.plant_id);
    return `<div class="s91pm-modal" data-pmx="cancel-record"><section class="s91pm-modal-card" role="dialog" aria-modal="true" aria-labelledby="s91pm-modal-title" data-pmx="dialog">`+
      `<header class="s91pm-modal-head"><div><small class="s91pm-eyebrow">${preview?'CHECKLIST PREVIEW':'RECORD PM'}</small>`+
      `<h2 id="s91pm-modal-title">${e(a.equipment_id)}</h2><p>${e(a.equipment)} · ${dlabel(a.date)}${plant?' · '+e(plant.name):''}</p></div>`+
      `<button type="button" class="s91pm-modal-x" data-pmx="cancel-record" aria-label="Close">×</button></header>`+
      `${checkForm(s,a)}</section></div>`;
  }
  function render(s) {
    if(active!==s)return;
    const p=s.data?.plants.find(x=>x.site_code===s.siteCode);
    if(s.loading&&!s.data){s.host.innerHTML='<div class="s91pm"><div class="s91pm-panel s91pm-empty" role="status">Loading monthly PM tracking…</div></div>';return;}
    if(s.error&&!s.data){s.host.innerHTML=`<div class="s91pm"><div class="s91pm-panel s91pm-empty" role="alert"><b>PM tracking unavailable</b><p>${e(s.error)}</p>${btn("Retry","reload")}</div></div>`;return;}
    if(s.siteCode&&!p){s.host.innerHTML='<div class="s91pm s91pm-empty">Plant not available in your assigned scope.</div>';return;}
    if(s.restoreScroll!=null){const y=s.restoreScroll;s.restoreScroll=null;setTimeout(()=>{if(typeof global.scrollTo==="function")global.scrollTo(0,y);},0);}
    s.host.innerHTML=`<div class="s91pm">${s.notice?`<div class="s91pm-notice" role="status">${e(s.notice)}</div>`:''}${s.error?`<div class="s91pm-callout" role="status">Showing last successful PM data · ${e(s.error)} ${btn("Retry","reload")}</div>`:''}${s.data.legacy_truncated?'<div class="s91pm-callout">Existing record list truncated. Select an individual plant to see its records.</div>':''}${s.view==='calendar'?calendar(s,p):p?plant(s,p):portfolio(s)}${formOverlay(s,p)}${recordedOverlay(s)}</div>`;
    global.Solar91Drafts?.attachAll();
    s.host.querySelectorAll("[data-pmx-recorded-photos]").forEach(node=>{node._activity=s.activities.find(x=>x.id===node.dataset.pmxRecordedPhotos)||null;loadRecordedPhotos(node);});
    const form=s.host.querySelector("[data-pmx-submit-form]"),formActivity=s.activities.find(a=>a.id===s.selected);
    if(form)updateChecklistProgress(form,formActivity,s);
  }
  let pollTimer=null;
  const recent=new Map();
  // The cache is keyed by the request itself. Keying it by screen state instead made the plant
  // PM page and its calendar two different keys for one identical URL, so opening the calendar
  // refetched the payload the page had just loaded. Measured: see tests/test_pm_request_cache.py.
  function trackingUrl(s){let url='/api/pm-plan/tracking?month='+encodeURIComponent(s.month)+(s.siteCode?'&site_code='+encodeURIComponent(s.siteCode)+'&compact=true':'&summary=true');if(!s.siteCode&&s.isAssignee&&s.pmPlantView==="mine")url+='&assigned_plants=true';if(!s.siteCode&&s.view==="overview"){if(s.selectedDate)url+='&date='+encodeURIComponent(s.selectedDate);if(s.compliance)url+='&compliance='+encodeURIComponent(s.compliance);}return url;}
  const cacheKey=s=>trackingUrl(s);
  function remember(s){const k=cacheKey(s);recent.delete(k);recent.set(k,{at:Date.now(),data:s.data});while(recent.size>12)recent.delete(recent.keys().next().value);}
  function routeMatches(s){const n=nav()?.getState?.();if(!n)return true;return (n.activeView==='plant-sub'?n.selectedSubPage==='pm'&&n.selectedPlant===s.siteCode:n.activeView==='view-sub'&&n.selectedViewPage==='pm'&&!s.siteCode)&&!!n.pmCalendarOpen===(s.view==='calendar');}
  function visible(s){return active===s&&routeMatches(s)&&s.host.isConnected&&s.host.offsetParent!==null&&document.visibilityState==='visible'&&!!s.host.querySelector('.s91pm');}
  function busy(s){return s.saving||s.editorOpen||s.form||s.recordedOpen||!!s.host.querySelector('form[data-pmx-action-form] textarea')?.value||!!s.host.querySelector('form :focus')||!!(document.activeElement&&s.host.contains(document.activeElement)&&document.activeElement.matches('input,select,textarea'));}
  function planPoll(s){clearTimeout(pollTimer);if(!visible(s))return;const slow=global.navigator?.connection?.saveData||/2g|3g/.test(global.navigator?.connection?.effectiveType||'');pollTimer=setTimeout(()=>{if(visible(s)&&!busy(s)&&global.navigator?.onLine!==false&&!s.loading)load(s,true);else if(visible(s))planPoll(s);},Math.max(s.backoff||60000,slow?120000:60000)+Math.random()*5000);}
  async function load(s,background=false) {
    const token=++s.token,hadError=!!s.error;s.loading=true;s.error="";if(!s.data)render(s);
    try{const url=trackingUrl(s);const data=await api().request(url);if(active!==s||s.token!==token||!routeMatches(s))return;const serverIsAssignee=data.role==="Assignee";if(serverIsAssignee!==s.isAssignee){s.isAssignee=serverIsAssignee;if(!s.isAssignee)s.pmPlantView="all";if(trackingUrl(s)!==url){s.loading=false;return load(s,background);}}if(!s.isAssignee)s.pmPlantView="all";
      if(background&&(!visible(s)||busy(s))){s.loading=false;planPoll(s);return;}
      const same=background&&!hadError&&s.data&&JSON.stringify({...s.data,as_of:null})===JSON.stringify({...data,as_of:null});s.data=data;enrich(s);remember(s);s.loading=false;s.backoff=60000;if(!same)render(s);else {const stamp=s.host.querySelector("[data-pmx-updated]");if(stamp)stamp.textContent=updatedLabel(s); }
    }catch(err){if(active!==s||s.token!==token||!routeMatches(s))return;s.loading=false;s.error=err?.message||'Could not load PM tracking.';s.backoff=Math.min(300000,(s.backoff||60000)*2);if(!background||visible(s)&&!busy(s))render(s);}
    planPoll(s);
  }
  function changeMonth(s,m){if(!monthKey(m))return;s.month=rememberedMonth=m;s.day='';s.selectedDate='';s.selected='';s.form='';s.recordedOpen='';s.notice='';s.data=null;load(s);}
  function changeSelectedDate(s,value){if(value&&value.slice(0,7)!==s.month){render(s);return;}s.selectedDate=value||'';s.selected='';s.form='';s.recordedOpen='';s.data=null;load(s);}
  function changeCompliance(s,value){s.compliance=value;s.data=null;load(s);}
  function exportRows(s){const rows=[...s.activities,...s.legacy];const plants=new Map(s.data.plants.map(p=>[p.id,p]));const safe=v=>{let x=String(v??'');if(/^[\s]*[=+@-]/.test(x))x="'"+x;return '"'+x.replaceAll('"','""')+'"';};const body=[['Plant','Code','Date','Equipment','Equipment ID','Source','Status','Overdue','Permission','Inspected on','Engineer','Reviewed by'],...rows.map(a=>[plants.get(a.plant_id)?.name,plants.get(a.plant_id)?.site_code,a.date,a.equipment,a.equipment_id,a.source,a.label,a.late?'Yes':'No',a.permission,a.inspected_on,a.submitted_name,a.reviewed_name])].map(r=>r.map(safe).join(',')).join('\r\n');const url=URL.createObjectURL(new Blob(['\ufeff'+body],{type:'text/csv;charset=utf-8'}));const link=document.createElement('a');link.href=url;link.download='Solar91-PM-'+s.month+'.csv';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
  async function openSchedule(s){
    if(active!==s||!routeMatches(s)||!canManageSchedule(s)||s.editorOpen)return;s.editorOpen=true;
    const d=document.createElement('dialog');d.className='s91pm-editor';d.setAttribute('aria-labelledby','pm-editor-title');
    document.body.append(d);const base='/api/pm-plan/schedules';
    // Opened from a plant's own PM calendar: that plant only, pre-selected and not swappable from
    // here, so this editor can never drift into scheduling a different plant by accident. Opened
    // from the portfolio overview: unchanged, starts with no plant picked, any plant selectable.
    const lockedPlant=!!s.siteCode;
    let model=null,scope='future',draft={},preview=null,working=false,code=s.siteCode||'',period=s.month,seq=0,plantOptions=[];
    // ── Setting up the plants that have no PM schedule at all ──────────────────────
    // A plant added to the portfolio has no recurring rules, so its whole row on the matrix
    // reads "Not planned" and every cell "Not scheduled". Picking this entry instead of a
    // plant gives every such plant the same ten single-visit days in one batch, which is the
    // only way a new site gets a schedule without being opened one at a time.
    //
    // Inverter rounds are deliberately not part of a batch: every plant has its own number of
    // inverters, and a count invented for a site that does not have it would schedule visits
    // to inverters that do not exist. They are set in that plant's own editor afterwards.
    const ALL='__unplanned__';
    const setupMode=()=>code===ALL;
    let setup=null,setupDays={},setupPicked=new Set(),setupPreview=null;
    // A save can report its own history-protection or legacy-conflict rules refusing some
    // (or every) requested change: the request still succeeds, so there is nothing to retry,
    // and none of this is an error -- but it means part of what was asked for never happened.
    // Closing the dialog and leaving that in a one-line status toast reads exactly like
    // "saved" to someone skimming, so the dialog stays open with the reasons spelled out
    // until they are acknowledged.
    let saveRefused=[];
    const bulkEnabled=s.data?.role==='O&M Head';let bulkRows=[],bulkPlants=[],bulkLoaded=false,bulkLoading=false,bulkError='',bulkMessage='',bulkOpen=false,bulkSearch='',bulkReason='',bulkPeriod=s.month,bulkSelected=new Set(),bulkSeq=0;
    // Photo-evidence waivers: PM dates whose checkpoint photos may be missing. O&M Head only,
    // same as the batch authorization above, and in the same dialog so there is one place the
    // O&M Head goes when a record cannot be completed.
    const wvBase='/api/pm-plan/tracking/photo-waivers';
    let wvRows=[],wvLoaded=false,wvLoading=false,wvError='',wvMessage='',wvOpen=false,
        wvFrom='',wvTo='',wvReason='',wvMax=0,wvMaxDays=0,wvSeq=0;
    const key=x=>x.equipment+'|'+(x.inverter_no||'');const label=x=>x.inverter_no?'Inverter '+x.inverter_no:x.equipment;
    const dirty=()=>setupMode()?Object.keys(setupDays).length>0:Object.keys(draft).length>0;
    function close(){if(working)return;if(dirty()&&!global.confirm('Discard unsaved schedule changes?'))return;d.close();}
    d.addEventListener('cancel',ev=>{ev.preventDefault();close();});d.addEventListener('close',()=>{s.editorOpen=false;seq++;d.remove();if(active===s)planPoll(s);});
    // One definition of "eligible" and one of "matches the search", shared by the markup and by
    // the select-all button, so the button can never act on a different set than the one on
    // screen.
    function bulkCandidates(){
      return bulkRows.filter(activity=>activity.blocker&&['Scheduled','Returned'].includes(activity.status)&&activity.permission!=='Granted');
    }
    function bulkShown(){
      const byId=new Map(bulkPlants.map(plant=>[plant.id,plant]));
      const query=bulkSearch.trim().toLowerCase();
      return bulkCandidates().filter(activity=>{
        const plant=byId.get(activity.plant_id);
        const text=[plant?.name,plant?.site_code,activity.equipment,activity.equipment_id,activity.date,
          activity.blocker?.equipment_id,activity.blocker?.date].join(' ').toLowerCase();
        return !query||text.includes(query);
      });
    }
    function renderBulk(){
      const byId=new Map(bulkPlants.map(plant=>[plant.id,plant]));
      const candidates=bulkCandidates();
      // Every eligible activity is in the markup; the ones the search excludes are marked
      // `hidden` rather than left out. Typing then shows and hides rows that are already there
      // (filterBulkRows), which keeps the caret in the search box -- and, because nothing was
      // dropped, widening the search brings rows back instead of needing a full redraw.
      const shown=bulkShown();
      const shownIds=new Set(shown.map(activity=>activity.id));
      return `<details class="s91pm-editor-bulk" data-ed-bulk-panel ${bulkOpen?'open':''}><summary>Unlock multiple blocked activities</summary><p>O&amp;M Head one-time authorization for checked activities only. Dates and earlier activity statuses stay unchanged.</p><label>Activity month<input type="month" data-ed-bulk-period value="${e(bulkPeriod)}" ${working?'disabled':''}></label>${bulkError?`<p role="alert" class="s91pm-editor-message">${e(bulkError)} <button type="button" data-ed="bulk-retry">Refresh activities</button></p>`:''}${bulkMessage?`<p role="status" class="s91pm-editor-message">${e(bulkMessage)}</p>`:''}${bulkLoading?'<p role="status">Loading blocked activities…</p>':bulkLoaded?`<label>Search plant, code or equipment<input type="search" data-ed-bulk-search value="${e(bulkSearch)}" placeholder="Plant name, code or equipment"></label><p data-ed-bulk-count role="status">${shown.length} shown · ${candidates.length} eligible activities · ${bulkSelected.size} selected</p><p class="s91pm-editor-bulk-actions"><button type="button" data-ed="bulk-select-shown" ${working||!shown.length?'disabled':''}>Select all ${shown.length} shown</button><button type="button" data-ed="bulk-clear-selection" ${working||!bulkSelected.size?'disabled':''}>Clear selection</button></p><div class="s91pm-editor-bulk-list">${candidates.map(activity=>{const plant=byId.get(activity.plant_id),plantLabel=plant?`${plant.name} · ${plant.site_code}`:activity.plant_id;const searchText=[plantLabel,activity.equipment,activity.equipment_id,activity.date,activity.blocker.equipment_id,activity.blocker.date].join(' ').toLowerCase();return `<label class="s91pm-editor-bulk-row" data-ed-bulk-row data-search="${e(searchText)}" ${shownIds.has(activity.id)?'':'hidden'}><input type="checkbox" data-ed-bulk-check value="${e(activity.id)}" ${bulkSelected.has(activity.id)?'checked':''} ${working?'disabled':''}><span><b>${e(plantLabel)} · ${e(activity.equipment_id)} · ${dlabel(activity.date)}</b><small>${e(activity.equipment)} · blocked by ${e(activity.blocker.equipment_id)} · ${dlabel(activity.blocker.date)}</small></span></label>`;}).join('')}</div><p class="s91pm-foot" data-ed-bulk-empty ${shown.length?'hidden':''}>No blocked activities match this search.</p><label>Reason for this batch<textarea data-ed-bulk-reason rows="3" maxlength="4000" placeholder="Why are these selected activities being authorized?">${e(bulkReason)}</textarea></label><p class="s91pm-foot" data-ed-bulk-limit hidden>Select no more than 200 activities per batch.</p><p class="s91pm-foot">Each authorization applies only to its selected activity.</p><button type="button" class="s91pm-primary" data-ed="bulk-grant" ${working||!bulkSelected.size||bulkSelected.size>200||!bulkReason.trim()?'disabled':''}>Authorize ${bulkSelected.size} selected activities</button><button type="button" data-ed="bulk-retry" ${working?'disabled':''}>Refresh activities</button>`:'<button type="button" data-ed="bulk-retry">Load blocked activities</button>'}</details>`;
    }
    function renderWaivers(){
      const rows=wvRows.map(w=>`<li class="s91pm-editor-waiver-row"><span><b>${e(dlabel(w.from))} – ${e(dlabel(w.to))}</b><small>${e(w.reason||'No reason recorded')}${w.set_by?' · '+e(w.set_by):''}${w.set_at?' · '+e(w.set_at):''}</small></span><button type="button" data-ed="wv-remove" data-wv-from="${e(w.from)}" data-wv-to="${e(w.to)}" ${working?'disabled':''}>Remove</button></li>`).join('');
      const full=wvMax&&wvRows.length>=wvMax;
      const ready=wvFrom&&wvTo&&wvFrom<=wvTo&&wvReason.trim();
      return `<details class="s91pm-editor-waiver" data-ed-wv-panel ${wvOpen?'open':''}><summary>Allow PM records without checkpoint photos</summary>`+
        `<p>For PM visits on the dates you choose, the record can be submitted even though its Before photos, its After photos, or both were never taken. Use it when checkpoint photos will be unavailable for those visits.</p>`+
        `<p class="s91pm-foot"><b>These records may carry no photo evidence.</b> The checklist results, inspection date and approval route are unchanged. Dates are the <b>PM visit dates</b>, not the days the photos are uploaded. You may set a waiver ahead of a scheduled visit; it does not allow submission before that visit's scheduled date. Every waiver, and every record submitted without its photos, is written to the audit log.</p>`+
        (wvError?`<p role="alert" class="s91pm-editor-message">${e(wvError)} <button type="button" data-ed="wv-retry">Retry</button></p>`:'')+
        (wvMessage?`<p role="status" class="s91pm-editor-message">${e(wvMessage)}</p>`:'')+
        (wvLoading?'<p role="status">Loading waived dates…</p>':wvLoaded?
          `${wvRows.length?`<ul class="s91pm-editor-waiver-list">${rows}</ul>`:'<p class="s91pm-foot" data-ed-wv-empty>No dates are waived. Every PM visit needs its full set of checkpoint photos.</p>'}`+
          `<div class="s91pm-editor-waiver-add"><label>First PM date<input type="date" data-ed-wv-from value="${e(wvFrom)}" ${working||full?'disabled':''}></label>`+
          `<label>Last PM date<input type="date" data-ed-wv-to value="${e(wvTo)}" ${working||full?'disabled':''}></label></div>`+
          `<label>Reason<textarea data-ed-wv-reason rows="2" maxlength="500" placeholder="Why can these visits be completed without their photos?" ${working||full?'disabled':''}>${e(wvReason)}</textarea></label>`+
          (full?`<p class="s91pm-foot">Keep to ${wvMax} waivers or fewer; remove one that is no longer needed first.</p>`:
            `<p class="s91pm-foot">A waiver covers at most ${wvMaxDays} days. Add another window for a longer backlog.</p>`)+
          `<button type="button" class="s91pm-primary" data-ed="wv-add" ${working||full||!ready?'disabled':''}>Waive photos for these PM dates</button>`
        :'<button type="button" data-ed="wv-retry">Load waived dates</button>')+
        `</details>`;
    }
    /** The plant picker, with the "every plant that has none" entry above the plants. */
    function plantControl(){
      const unplanned=lockedPlant?'':option(ALL,'All plants with no PM schedule yet',code);
      return `<label>Plant<select data-ed="plant" ${working||lockedPlant?'disabled':''}>`+
        (lockedPlant?'':'<option value="">Select a plant</option>')+unplanned+
        plantOptions.map(p=>option(p.site_code,p.name+' · '+p.site_code,code)).join('')+
        `</select></label>`;
    }
    function setupChanges(){
      return (setup?.equipment||[]).filter(k=>setupDays[k]!=null)
        .map(k=>({equipment:k,inverter_no:null,day:setupDays[k]}));
    }
    function setupReady(){
      return !!setup&&setupPicked.size>0&&setupPicked.size<=setup.max&&
        (setup.equipment||[]).every(k=>setupDays[k]!=null);
    }
    function drawSetup(message=''){
      if(!d.isConnected)return;
      const plants=setup?.plants||[];
      const chosen=(setup?.equipment||[]).filter(k=>setupDays[k]!=null).length;
      const total=setup?.equipment?.length||0;
      const over=!!setup&&setupPicked.size>setup.max;
      const list=plants.map(p=>`<label class="s91pm-editor-setup-plant"><input type="checkbox" data-ed-setup-plant="${e(p.site_code)}" value="${e(p.site_code)}" ${setupPicked.has(p.site_code)?'checked':''} ${working?'disabled':''}><span>${e(p.name)} · ${e(p.site_code)}</span><small>${p.inverter_count?e(p.inverter_count)+' inverters configured — set their rounds in this plant\u2019s own editor':'No inverter count saved yet'}</small></label>`).join('');
      d.innerHTML=`<div class="s91pm-editor-head"><div><h2 id="pm-editor-title">PM schedule editor</h2><p>Give the plants that have no schedule their maintenance days.</p></div><button type="button" data-ed="close" aria-label="Close schedule editor" ${working?'disabled':''}>×</button></div>`+
        `<div class="s91pm-editor-body"><div class="s91pm-editor-controls">${plantControl()}<label>Period<input type="month" min="2026-12" value="${e(period)}" data-ed="period" ${working?'disabled':''}></label></div>`+
        (message?`<p role="status" class="s91pm-editor-message">${e(message)}</p>`:'')+
        (!setup?'':!plants.length
          ?`<p class="s91pm-editor-message">Every active plant already has a PM schedule. There is nothing to set up here — pick a plant above to change the one it has.</p>`
          :`<p><strong>${plants.length} plant${plants.length===1?'':'s'} ha${plants.length===1?'s':'ve'} no PM schedule.</strong> Choose a day for each of the ${total} equipment types; every plant you tick is given those same days, every month from ${e(period)} on. Inverter rounds are not set here — open each plant afterwards and set them against its own inverter count.</p>`+
           `<div class="s91pm-editor-layout"><div class="s91pm-editor-items">${(setup.equipment||[]).map(k=>`<label>${e(setup.labels?.[k]||k)}<select aria-label="${e(k)} day" data-ed-setup-day="${e(k)}" ${working?'disabled':''}>${option('','Not scheduled',String(setupDays[k]??''))}${Array.from({length:31},(_,j)=>option(String(j+1),'Day '+(j+1),String(setupDays[k]??''))).join('')}</select></label>`).join('')}</div>`+
           `<div class="s91pm-editor-setup-plants"><div class="s91pm-editor-setup-head"><b>Plants to set up</b><button type="button" data-ed="setup-all" ${working?'disabled':''}>Select all</button><button type="button" data-ed="setup-none" ${working?'disabled':''}>Clear</button></div>${list}`+
           (over?`<p role="alert" class="s91pm-editor-message">${setupPicked.size} selected — ${setup.max} plants is the most one batch may set up. Untick some and run the batch again for the rest.</p>`:'')+
           `</div></div>`)+
        (setupPreview?`<section class="s91pm-editor-preview"><h3>Confirm batch</h3><p>${setupPreview.plants.length} plant${setupPreview.plants.length===1?'':'s'} will be given a schedule across ${e(setupPreview.months.join(', ')||'no generated month')}. ${setupPreview.skipped.length} skipped.</p>`+
          (setupPreview.skipped.length?`<p role="alert" class="s91pm-editor-message">${setupPreview.skipped.length} plant${setupPreview.skipped.length===1?'':'s'} cannot be set up and will be left alone:</p><ul class="s91pm-editor-waiver-list">${setupPreview.skipped.map(x=>`<li>${e(x.name+' · '+x.site_code+' — '+x.reason)}</li>`).join('')}</ul>`:'')+
          `<details><summary>Review the plants and their days</summary>${Object.entries(setupPreview.equipment).map(([k,day])=>`<div>${e(k)}: day ${e(day)}</div>`).join('')}${setupPreview.plants.map(x=>`<div>${e(x.name+' · '+x.site_code+' — '+x.activities+' activities')}</div>`).join('')}</details></section>`:'')+
        `</div>`+
        `<footer class="s91pm-editor-foot"><span>${chosen} of ${total} equipment types · ${setupPicked.size} plant${setupPicked.size===1?'':'s'} selected</span><button type="button" data-ed="close" ${working?'disabled':''}>Cancel</button><button type="button" data-ed="setup-preview" ${working||!setupReady()?'disabled':''}>Preview changes</button>${setupPreview&&setupPreview.plants.length?`<button type="button" class="s91pm-primary" data-ed="setup-save" ${working?'disabled':''}>Confirm &amp; save</button>`:''}</footer>`;
    }
    function drawSchedule(message=''){
      if(!d.isConnected)return;
      const monthDays=new Date(Date.UTC(+period.slice(0,4),+period.slice(5,7),0)).getUTCDate();
      const original=x=>scope==='future'?x.rule_day:x.day;const value=x=>Object.hasOwn(draft,key(x))?draft[key(x)]:original(x);
      const changes=model?model.items.filter(x=>Object.hasOwn(draft,key(x))&&value(x)!==original(x)).length:0;
      // Under "From now on" the control edits the RECURRING RULE (rule_day); under "This month
      // only" it edits this month's actual activity (day). Those two are different numbers
      // whenever a past save moved the rule but could not move the activity -- a protected or
      // conflicting activity is refused, the rule still changes, and the editor then shows the
      // rule while the plant calendar shows the activity, with nothing on screen admitting they
      // disagree. Say it, per item, with the real date the calendar is showing.
      const drift=x=>{
        if(scope!=='future'||x.day==null||x.rule_day==null||x.day===x.rule_day)return '';
        const stamp=period+'-'+String(Math.min(x.day,monthDays)).padStart(2,'0');
        return ` <small class="s91pm-editor-drift">This month’s activity is still on ${e(dlabel(stamp))} — the rule below applies from next month</small>`;
      };
      const items=model?.items||[];const days=Array.from({length:monthDays},(_,i)=>i+1);
      const offset=(new Date(period+'-01T00:00:00Z').getUTCDay()+6)%7;
      d.innerHTML=`<div class="s91pm-editor-head"><div><h2 id="pm-editor-title">PM schedule editor</h2><p>Assign exact maintenance days. Save one batch.</p></div><button type="button" data-ed="close" aria-label="Close schedule editor" ${working?'disabled':''}>×</button></div><div class="s91pm-editor-body"><div class="s91pm-editor-controls">${plantControl()}<label>Period<input type="month" min="2026-12" value="${e(period)}" data-ed="period" ${working?'disabled':''}></label>${model?.exists?`<label>Apply scope<select data-ed="scope" ${working?'disabled':''}>${option('future','From now on',scope)}${option('month','This month only',scope)}</select></label>`:''}</div>${message?`<p role="status" class="s91pm-editor-message">${e(message)}</p>`:''}${saveRefused.length?`<p role="alert" class="s91pm-editor-message">Saved, but ${saveRefused.length} of the requested change${saveRefused.length===1?' was':'s were'} not applied:</p><ul class="s91pm-editor-waiver-list">${saveRefused.map(x=>`<li>${e(x.month+' · '+x.equipment+' · '+(x.from||'New')+' → '+(x.to||'Remove')+' — '+x.reason)}</li>`).join('')}</ul>`:''}${model?`<p><strong>${e(model.name)}</strong> · ${model.inverter_count} configured inverters · ${model.exists?'Edit recurring schedule':'Create recurring schedule'}</p>${model.inverter_count?'':`<p class="s91pm-editor-message">No inverter count is saved for this plant, so only the ten single-visit equipment types can be scheduled here. Save its number of inverters under PM unit configuration, then reopen this editor to give the inverter rounds their days.</p>`}${scope==='future'&&model.exists&&period!==model.effective_month?`<p>Recurring changes start ${e(model.effective_month)}. Select that period or use this month only.</p>`:''}<div class="s91pm-editor-layout"><div class="s91pm-editor-items">${items.map((x,i)=>`<label>${e(label(x))}${x.protected?(scope==='month'
        // An O&M Head or an Assignee may re-date any activity, whatever it carries -- that is the
        // product decision, and the server plans it. Nothing is lost by the move: the activity
        // keeps its id, so its checklist, evidence and approval travel with it and the audit log
        // records the before and after. What the editor must not do is move a visit with a record
        // against it silently, so the note warns instead of refusing, and names the record.
        ?` <small class="s91pm-editor-carried">Carries history · activity ${e(x.protected_reason||'is protected')} — re-dating it moves that record too</small>`
        :` <small class="s91pm-editor-carried">Activity ${e(x.protected_reason||'is protected')} · the new day applies from next month; this month’s activity stays put</small>`):''}${drift(x)}<select aria-label="${e(label(x))} day" data-ed-item="${i}" ${working?'disabled':''}>${option('','Not scheduled',String(value(x)??''))}${Array.from({length:31},(_,j)=>option(String(j+1),'Day '+(j+1),String(value(x)??''))).join('')}</select></label>`).join('')}</div><div class="s91pm-editor-calendar"><div class="s91pm-editor-grid">${['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].map(t=>`<b>${t}</b>`).join('')}${'<div></div>'.repeat(offset)}${days.map(day=>`<div class="s91pm-editor-day"><b>${day}</b>${items.filter(x=>value(x)!=null&&Math.min(value(x),monthDays)===day).map(x=>`<span title="${e(label(x))}">${e(x.inverter_no?'INV '+x.inverter_no:short[x.equipment]||x.equipment)}</span>`).join('')}</div>`).join('')}</div><p>${scope==='future'?'This grid shows the <b>recurring rule</b>, not this month&rsquo;s actual activities &mdash; the plant calendar is the record of those. ':''}Days beyond month end are clamped to the last day. Multiple inverters may share a day.</p></div></div>`:''}${preview?`<section class="s91pm-editor-preview"><h3>Confirm batch</h3><p>Generated months considered: ${e(preview.months.join(', ')||'None yet')}. ${preview.changes.length} activity changes · ${preview.rule_changes.length} rule changes · ${preview.refused.length} conflicting items skipped.${preview.changes.filter(x=>x.carried).length?' '+preview.changes.filter(x=>x.carried).length+' of these re-date an activity that already has a record against it.':''}</p><p>Months with activity changes: ${e([...new Set(preview.changes.map(x=>x.month))].join(', ')||'None')}.</p>${preview.refused.length?`<p role="alert" class="s91pm-editor-message">${preview.refused.length} requested change${preview.refused.length===1?'':'s'} will NOT be applied${preview.changes.length?'':' — saving now changes no activity'}:</p><ul class="s91pm-editor-waiver-list">${preview.refused.map(x=>`<li>${e(x.month+' · '+x.equipment+' · '+(x.from||'New')+' → '+(x.to||'Remove')+' — '+x.reason)}</li>`).join('')}</ul>`:''}<details><summary>Review proposed changes</summary>${preview.rule_changes.map(x=>`<div>${e(x.equipment)}: day ${e(x.from_day??'—')} → ${e(x.to_day??'remove')}</div>`).join('')}${preview.changes.map(x=>`<div>${e(x.month+' · '+x.equipment+' · '+(x.from||'New')+' → '+(x.to||'Remove')+(x.carried?' — carries history: '+x.carried:''))}</div>`).join('')}${preview.refused.map(x=>`<div>${e(x.month+' · '+x.equipment+' · '+x.reason)}</div>`).join('')}</details></section>`:''}</div><footer class="s91pm-editor-foot"><span>${changes} unsaved assignments</span><button type="button" data-ed="close" ${working?'disabled':''}>Cancel</button><button type="button" data-ed="preview" ${working||!model||!changes?'disabled':''}>Preview changes</button>${preview?`<button type="button" class="s91pm-primary" data-ed="save" ${working?'disabled':''}>Confirm &amp; save</button>`:''}</footer>`;
    }
    function draw(message=''){
      if(setupMode()){drawSetup(message);return;}
      drawSchedule(message);
      if(bulkEnabled){
        const panel=document.createElement('section');
        panel.className='s91pm-editor-bulk-wrap';
        panel.innerHTML=renderBulk()+renderWaivers();
        d.querySelector('.s91pm-editor-body')?.append(panel);
      }
    }
    async function readBulk(){
      const token=++bulkSeq;bulkLoading=true;bulkError='';bulkLoaded=false;bulkSelected.clear();draw();
      try{
        const result=await api().request('/api/pm-plan/tracking/bulk-grant-options?month='+encodeURIComponent(bulkPeriod));
        if(token!==bulkSeq||!d.isConnected)return;
        if(!Array.isArray(result.activities)||!Array.isArray(result.plants))throw new Error('The blocked activity list could not be read. Refresh and retry.');
        bulkRows=result.activities;bulkPlants=result.plants;bulkLoaded=true;
      }catch(err){
        if(token===bulkSeq)bulkError=err?.message||'The blocked activity list could not be loaded.';
      }finally{
        if(token===bulkSeq){bulkLoading=false;draw();}
      }
    }
    async function readWaivers(){
      const token=++wvSeq;wvLoading=true;wvError='';wvLoaded=false;draw();
      try{
        const result=await api().request(wvBase);
        if(token!==wvSeq||!d.isConnected)return;
        if(!Array.isArray(result.waivers))throw new Error('The waived dates could not be read. Retry.');
        wvRows=result.waivers;wvMax=result.maxWaivers||0;wvMaxDays=result.maxWindowDays||0;wvLoaded=true;
      }catch(err){
        if(token===wvSeq)wvError=err?.message||'The waived dates could not be loaded.';
      }finally{
        if(token===wvSeq){wvLoading=false;draw();}
      }
    }
    function syncBulkControls(){
      const count=d.querySelector('[data-ed-bulk-count]');
      const visible=[...d.querySelectorAll('[data-ed-bulk-row]')].filter(row=>!row.hidden).length;
      if(count){
        const eligible=bulkRows.filter(activity=>activity.blocker&&['Scheduled','Returned'].includes(activity.status)&&activity.permission!=='Granted').length;
        count.textContent=`${visible} shown · ${eligible} eligible activities · ${bulkSelected.size} selected`;
      }
      const selectShown=d.querySelector('[data-ed="bulk-select-shown"]');
      if(selectShown){selectShown.disabled=working||!visible;selectShown.textContent=`Select all ${visible} shown`;}
      const limit=d.querySelector('[data-ed-bulk-limit]');
      if(limit)limit.hidden=bulkSelected.size<=200;
      const button=d.querySelector('[data-ed="bulk-grant"]');
      if(button){button.disabled=working||!bulkSelected.size||bulkSelected.size>200||!bulkReason.trim();button.textContent=`Authorize ${bulkSelected.size} selected activities`;}
    }
    function syncWaiverControls(){
      // Enable/disable in place rather than redrawing: a redraw while someone is typing the
      // reason or picking a date takes the focus out from under them.
      const button=d.querySelector('[data-ed="wv-add"]');
      if(!button)return;
      const full=wvMax&&wvRows.length>=wvMax;
      const ready=wvFrom&&wvTo&&wvFrom<=wvTo&&wvReason.trim();
      button.disabled=!!(working||full||!ready);
    }
    function filterBulkRows(){
      const query=bulkSearch.trim().toLowerCase();let visible=0;
      d.querySelectorAll('[data-ed-bulk-row]').forEach(row=>{
        const matches=!query||row.dataset.search.includes(query);
        row.hidden=!matches;if(matches)visible+=1;
      });
      const empty=d.querySelector('[data-ed-bulk-empty]');
      if(empty)empty.hidden=visible!==0;
      syncBulkControls();
    }
    async function read(){const token=++seq;model=null;draft={};preview=null;saveRefused=[];working=true;
      if(setupMode()){
        // Reloading the list starts the batch over, so the days go with it: the plant and
        // period controls warn that unsaved assignments will be discarded, and they are.
        setup=null;setupPreview=null;setupDays={};draw('Loading the plants with no schedule…');
        try{
          const result=await api().request(base+'/bulk/unplanned');
          if(token!==seq||!d.isConnected)return;
          setup=result;
          // Everything that can go in one batch starts ticked: the usual run is "set up the
          // new plants", and unticking the odd one is less work than ticking twenty.
          setupPicked=new Set((result.plants||[]).slice(0,result.max).map(p=>p.site_code));
        }catch(err){if(token===seq){working=false;draw(err.message||'The plants with no schedule could not be loaded.');}return;}
        if(token===seq){working=false;draw();}
        return;
      }
      draw('Loading schedule…');try{if(code){const result=await api().request(base+'/'+encodeURIComponent(code)+'?month='+encodeURIComponent(period));if(token!==seq)return;model=result;
      // PM is managed one month at a time, so the editor opens on the month on screen: the
      // control then edits the activity the plant calendar is actually showing, and a save
      // lands on this month rather than from next month onwards. "From now on" stays available
      // in the dropdown for a genuine recurring change.
      //
      // Two cases must still start recurring, because the server refuses "this month only" for
      // them: creating a plant's first schedule (mode "create" requires recurring scope), and a
      // month that has not been generated yet (there are no activities in it to move).
      scope=(result.exists&&result.month_generated)?'month':'future';} }catch(err){if(token===seq){working=false;draw(err.message);return;}}if(token===seq){working=false;draw();}}
    function payload(){return {month:period,mode:model.exists?'edit':'create',scope,changes:model.items.filter(x=>Object.hasOwn(draft,key(x))&&draft[key(x)]!==(scope==='future'?x.rule_day:x.day)).map(x=>({equipment:x.equipment,inverter_no:x.inverter_no,day:draft[key(x)]}))};}
    d.addEventListener('toggle',ev=>{if(!bulkEnabled||!ev.target.matches?.('[data-ed-bulk-panel]'))return;bulkOpen=ev.target.open;if(bulkOpen&&!bulkLoaded&&!bulkLoading)readBulk();},true);
    d.addEventListener('toggle',ev=>{if(!bulkEnabled||!ev.target.matches?.('[data-ed-wv-panel]'))return;wvOpen=ev.target.open;if(wvOpen&&!wvLoaded&&!wvLoading)readWaivers();},true);
    d.addEventListener('input',ev=>{
      if(ev.target.matches('[data-ed-bulk-search]')){bulkSearch=ev.target.value;filterBulkRows();return;}
      if(ev.target.matches('[data-ed-bulk-reason]')){bulkReason=ev.target.value;syncBulkControls();return;}
      if(ev.target.matches('[data-ed-wv-reason]')){wvReason=ev.target.value;syncWaiverControls();}
    });
    d.addEventListener('change',ev=>{
      const el=ev.target;
      if(el.matches('[data-ed-bulk-check]')){
        if(working)return;
        if(el.checked)bulkSelected.add(el.value);else bulkSelected.delete(el.value);
        syncBulkControls();return;
      }
      if(bulkEnabled&&el.matches('[data-ed-bulk-period]')){
        if(!/^\d{4}-(0[1-9]|1[0-2])$/.test(el.value)){bulkError='Choose a valid activity month.';draw();return;}
        bulkPeriod=el.value;bulkMessage='';readBulk();
      }
      if(el.matches('[data-ed-wv-from]')){wvFrom=el.value;wvMessage='';syncWaiverControls();return;}
      if(el.matches('[data-ed-wv-to]')){wvTo=el.value;wvMessage='';syncWaiverControls();}
    });
    d.addEventListener('click',async ev=>{
      const node=ev.target.closest('[data-ed]');
      const action=node?.dataset.ed;
      if(action==='wv-retry'){if(!working&&!wvLoading)await readWaivers();return;}
      if(action==='wv-remove'){
        if(working)return;
        const from=node.dataset.wvFrom,to=node.dataset.wvTo;
        if(!global.confirm('Require checkpoint photos again for PM visits from '+from+' to '+to+'?'))return;
        working=true;wvError='';wvMessage='';draw();
        try{
          const result=await api().request(wvBase+'?start='+encodeURIComponent(from)+'&end='+encodeURIComponent(to),{method:'DELETE'});
          working=false;wvRows=result.waivers||[];
          wvMessage='Checkpoint photos are required again for '+from+' to '+to+'.';
        }catch(err){working=false;wvError=err?.message||'The waiver could not be removed.';}
        draw();return;
      }
      if(action==='wv-add'){
        if(working||!wvFrom||!wvTo||!wvReason.trim())return;
        working=true;wvError='';wvMessage='';draw();
        try{
          const result=await api().request(wvBase,{method:'POST',body:{start:wvFrom,end:wvTo,reason:wvReason.trim()}});
          working=false;wvRows=result.waivers||[];
          wvMessage='PM visits from '+wvFrom+' to '+wvTo+' can now be completed without their checkpoint photos.';
          wvFrom='';wvTo='';wvReason='';
        }catch(err){working=false;wvError=err?.message||'The waiver could not be saved.';}
        draw();return;
      }
      if(action==='bulk-retry'){if(!working&&!bulkLoading)await readBulk();return;}
      if(action==='bulk-select-shown'){
        // Acts on exactly what the search has left on screen. The 200-per-batch limit is the
        // server's, so stop there rather than letting someone tick past it and be refused.
        if(working)return;
        const shown=bulkShown();
        for(const activity of shown){
          if(bulkSelected.size>=200&&!bulkSelected.has(activity.id))break;
          bulkSelected.add(activity.id);
        }
        const picked=shown.filter(activity=>bulkSelected.has(activity.id)).length;
        bulkMessage=picked<shown.length
          ? `Selected ${picked} of the ${shown.length} shown — 200 activities is the most one batch can authorize.`
          : '';
        draw();return;
      }
      if(action==='bulk-clear-selection'){if(working)return;bulkSelected.clear();bulkMessage='';draw();return;}
      if(action!=='bulk-grant')return;
      if(working)return;
      const activityIds=bulkCandidates().filter(activity=>bulkSelected.has(activity.id)).map(activity=>activity.id),reason=bulkReason.trim();
      if(!activityIds.length||activityIds.length>200||!reason)return;
      working=true;bulkError='';bulkMessage='';draw();
      try{
        const result=await api().request('/api/pm-plan/tracking/bulk-grant',{method:'POST',
          body:{activity_ids:activityIds,reason}});
        working=false;bulkSelected.clear();bulkReason='';
        bulkMessage=`Authorized ${result.count} selected activities. Their dates and earlier activity statuses were not changed.`;
        recent.clear();
        if(global.Solar91PortalData?.invalidate)global.Solar91PortalData.invalidate(true);
        else document.dispatchEvent(new CustomEvent('portal:data-invalidated'));
        if(active===s&&routeMatches(s)){s.notice=bulkMessage;load(s);}
        await readBulk();
      }catch(err){
        working=false;bulkError=err?.message||'The selected activities could not be authorized.';
        draw();
      }
    });
    d.addEventListener('change',ev=>{
      const el=ev.target;if(working)return;
      if(el.dataset.edSetupDay!==undefined){
        setupDays[el.dataset.edSetupDay]=el.value?Number(el.value):null;
        if(!el.value)delete setupDays[el.dataset.edSetupDay];
        setupPreview=null;const which=el.dataset.edSetupDay;draw();
        d.querySelector('[data-ed-setup-day="'+which.replace(/"/g,'\\"')+'"]')?.focus();
        return;
      }
      if(el.dataset.edSetupPlant!==undefined){
        if(el.checked)setupPicked.add(el.value);else setupPicked.delete(el.value);
        setupPreview=null;draw();return;
      }
    });
    d.addEventListener('change',ev=>{const el=ev.target;if(working)return;const a=el.dataset.ed;if(a==='plant'||a==='period'||a==='scope'){if(a!=='scope'&&dirty()&&!global.confirm('Discard unsaved assignments to change this selection?')){draw();return;}if(a==='plant'){code=el.value;read();}else if(a==='period'){if(el.value&&el.value>='2026-12'){period=el.value;read();}else draw('Choose December 2026 or later.');}else{scope=el.value;preview=null;draw();}return;}if(el.dataset.edItem!==undefined&&model){const x=model.items[Number(el.dataset.edItem)];const val=el.value?Number(el.value):null;const original=scope==='future'?x.rule_day:x.day;if(val===original)delete draft[key(x)];else draft[key(x)]=val;preview=null;const idx=el.dataset.edItem;draw();d.querySelector('[data-ed-item="'+idx+'"]')?.focus();}});
    d.addEventListener('click',async ev=>{
      const a=ev.target.closest('[data-ed]')?.dataset.ed;
      if(!setupMode()||!a||!a.startsWith('setup-')||working)return;
      if(a==='setup-all'){
        setupPicked=new Set((setup?.plants||[]).slice(0,setup?.max||0).map(p=>p.site_code));
        setupPreview=null;draw();return;
      }
      if(a==='setup-none'){setupPicked=new Set();setupPreview=null;draw();return;}
      if(!setupReady())return;
      const body={month:period,changes:setupChanges(),site_codes:[...setupPicked]};
      if(a==='setup-save'){
        if(!setupPreview)return;
        body.token=setupPreview.token;
      }
      working=true;draw(a==='setup-save'?'Setting up the selected plants…':'Checking the batch…');
      try{
        const result=await api().request(base+'/bulk/'+(a==='setup-save'?'save':'preview'),{method:'POST',body});
        if(a==='setup-preview'){working=false;setupPreview=result;draw();return;}
        setupDays={};setupPreview=null;recent.clear();
        if(global.Solar91PortalData?.invalidate)global.Solar91PortalData.invalidate(true);
        else document.dispatchEvent(new CustomEvent('portal:data-invalidated'));
        const done=`${result.plants.length} plant${result.plants.length===1?'':'s'} now have a PM schedule`+
          (result.skipped.length?`; ${result.skipped.length} skipped`:'')+'.';
        if(active===s&&routeMatches(s)){s.notice=done;load(s);}
        if(result.skipped.length){
          // Part of the batch did not happen. Closing here would read as "all done" to anyone
          // skimming, so the dialog stays open on the refreshed list with the reasons showing.
          await read();setupPreview=result;draw(done);
        }else{working=false;d.close();}
      }catch(err){working=false;setupPreview=null;draw(err.message||'The batch could not be completed.');}
    });
    d.addEventListener('click',async ev=>{const a=ev.target.closest('[data-ed]')?.dataset.ed;if(a==='close'){close();return;}if(!['preview','save'].includes(a)||working||!model)return;working=true;draw(a==='save'?'Saving atomically…':'Validating schedule…');try{const body=payload();if(a==='save')body.token=preview.token;const result=await api().request(base+'/'+encodeURIComponent(code)+'/'+a,{method:'POST',body});if(a==='preview'){working=false;preview=result;draw();return;}
        draft={};preview=null;recent.clear();
        if(global.Solar91PortalData?.invalidate)global.Solar91PortalData.invalidate(true);else document.dispatchEvent(new CustomEvent('portal:data-invalidated'));
        if(active===s&&routeMatches(s)){s.notice=`Schedule saved: ${result.changes.length} activities changed; ${result.refused.length} skipped.`;load(s);}
        if(result.refused.length){
          // Some of what was asked for was refused (an activity with evidence/review/a permission
          // request, or a clash with a legacy work order) -- the request still succeeded, so there
          // is nothing to retry, but closing the dialog here would make that refusal invisible: the
          // editor would simply vanish as if everything had gone through. Reload the current actual
          // state instead, and keep the dialog open with exactly what did not apply, and why.
          await read();
          saveRefused=result.refused;
          draw();
        }else{working=false;d.close();}
      }catch(err){working=false;preview=null;draw(err.message||'Request failed. Preview again before retrying.');}});
    d.showModal();working=true;draw('Loading available plants…');try{plantOptions=await api().request(base);if(!d.isConnected)return;if(period<'2026-12')period='2026-12';await read();}catch(err){working=false;draw(err.message||'Could not load plants.');}
  }
  const wired=new WeakSet();
  function wire(host){if(wired.has(host))return;wired.add(host);
    // Native disclosure controls keep long combined visits compact and mobile friendly.
    // Update only the expanded content, never re-render the form while recording.
    host.addEventListener('toggle',ev=>{const d=ev.target,s=active;if(!s||s.host!==host||!d.open||!d.dataset)return;
      const a=s.activities.find(x=>x.id===s.selected);if(!a)return;
      if(d.dataset.pmxGallery!==undefined){const activity=s.activities.find(x=>x.id===d.dataset.pmxGallery);if(activity&&!d._pmGallery)loadGallery(d,activity);return;}
      if(!s.form)return;
      if(d.dataset.pmxMeasure!==undefined){const i=Number(d.dataset.pmxMeasure),box=d.querySelector('.s91pm-measure-fields');if(box&&!box.children.length){const prev=a.checklist?.find(x=>x.task===a.checks[i]);box.innerHTML=measurementFields(i,prev?.measurements||[]);}return;}
      if(d.dataset.pmxGuide===undefined)return;const i=Number(d.dataset.pmxGuide),task=a.checks[i],box=d.querySelector('.s91pm-guide-content');if(!box)return;
      box.textContent='Loading inspection guidance…';pmGuidance(a.equipment).then(items=>{if(d.isConnected)showGuidance(d,items,task);}).catch(()=>{if(d.isConnected)box.textContent='Guidance unavailable. Close and reopen to retry; follow the approved site procedure.';});
    },true);
    host.addEventListener('click',ev=>{const s=active;if(!s||s.host!==host)return;if(ev.target.classList?.contains('s91pm-recorded-modal')){s.recordedOpen='';render(s);return;}const summaryExport=ev.target.closest('[data-pmx-export-summary]');if(summaryExport){summaryExport.disabled=true;const assigned=s.isAssignee&&s.pmPlantView==="mine"?"&assigned_plants=true":"";api().downloadFile('/api/pm-plan/tracking/summary/export?month='+encodeURIComponent(s.month)+assigned,'Solar91_PM_Summary.xlsx').catch(err=>global.alert(err?.message||'The PM summary could not be downloaded.')).then(()=>{summaryExport.disabled=false;});return;}
      const deletePhoto=ev.target.closest('[data-pmx-delete-photo]');
      if(deletePhoto){
        const activityId=deletePhoto.dataset.activityId,activity=s.activities.find(item=>item.id===activityId);
        if(!activity||deletePhoto.disabled||!global.confirm('Remove this PM photo? The checklist answers and approval status will not change.'))return;
        deletePhoto.disabled=true;deletePhoto.textContent='Removing…';
        api().request('/api/photos/gallery/'+encodeURIComponent(deletePhoto.dataset.pmxDeletePhoto),{method:'DELETE'}).then(result=>{
          if(typeof result.pm_photo_count==='number')activity.photo_count=result.pm_photo_count;
          recent.clear();global.Solar91PortalData?.invalidate?.(true);
          host.querySelectorAll('[data-pmx-photo-count]').forEach(node=>{
            if(node.dataset.pmxPhotoCount===activityId)node.textContent=`${activity.photo_count} saved photos`;
          });
          host.querySelectorAll('[data-pmx-recorded-photos]').forEach(node=>{
            if(node.dataset.pmxRecordedPhotos===activityId){node._photos=[];node._cursor=null;loadRecordedPhotos(node);}
          });
          host.querySelectorAll('[data-pmx-gallery]').forEach(node=>{
            if(node.dataset.pmxGallery!==activityId)return;
            const summary=node.querySelector('summary');if(summary)summary.textContent=`View PM Photos (${activity.photo_count})`;
            if(node.open)loadGallery(node,activity,true);else delete node._pmGallery;
          });
          global.Solar91PortalToast?.success('PM photo removed','The checklist answers and approval status are unchanged.');
        }).catch(err=>{
          global.Solar91PortalToast?.error('Photo not removed',err?.message||'Reconnect and retry.');
          deletePhoto.disabled=false;deletePhoto.textContent='Remove photo';
        });
        return;
      }
      const supplement=ev.target.closest('[data-pmx-supplement]');
      if(supplement){
        if(!["O&M Head","Assignee"].includes(s.data?.role))return;
        const source=supplement.dataset.pmxSupplement,activityId=supplement.dataset.activityId,plantId=supplement.dataset.plantId;
        const activity=s.activities.find(x=>x.id===activityId);
        if(!activity||!global.Solar91PhotoEvidence)return;
        supplement.disabled=true;
        const promise=source==='gallery'
          ?global.Solar91PhotoEvidence.pickFiles({multiple:true,maxFiles:10,accept:'image/jpeg,image/png,image/webp,image/*'})
          :global.Solar91PhotoEvidence.capture({multiple:true,maxFiles:10,minFiles:1,pendingFiles:[]});
        promise.then(result=>{
          if(!result.confirmed||!result.files.length)return;
          return global.Solar91PhotoEvidence.upload({
            plantId,category:'pm',linkType:'pm',linkId:activityId,
            files:result.files,submissionId:global.Solar91PhotoEvidence.submissionId(),
            uploadSource:source,
            onProgress:progress=>{
              supplement.textContent=progress.stage==='uploading'?'Uploading…':'Preparing…';
            }
          });
        }).then(result=>{
          if(!result)return;
          if(typeof result.pm_photo_count==='number')activity.photo_count=result.pm_photo_count;
          recent.clear();global.Solar91PortalData?.invalidate?.(true);
          host.querySelectorAll("[data-pmx-recorded-photos]").forEach(node=>{
            if(node.dataset.pmxRecordedPhotos===activityId){node._photos=[];node._cursor=null;loadRecordedPhotos(node);}
          });
          host.querySelectorAll('[data-pmx-photo-count]').forEach(node=>{
            if(node.dataset.pmxPhotoCount===activityId)node.textContent=`${activity.photo_count} saved photos`;
          });
          host.querySelectorAll('[data-pmx-gallery]').forEach(node=>{
            if(node.dataset.pmxGallery!==activityId)return;
            const summary=node.querySelector('summary');if(summary)summary.textContent=`View PM Photos (${activity.photo_count})`;
            if(node.open)loadGallery(node,activity,true);else delete node._pmGallery;
          });
          global.Solar91PortalToast?.success('Supplementary photos uploaded',`${result.records?.length||0} photo(s) added to the original PM record.`);
        }).catch(err=>{
          global.Solar91PortalToast?.error('Supplementary photos not saved',err?.message||'Reconnect and retry.');
        }).finally(()=>{
          supplement.disabled=false;
          supplement.textContent=source==='gallery'?'Add Photos':'Take Photo';
        });
        return;
      }
      const galleryNode=ev.target.closest('[data-pmx-gallery]');
      if(galleryNode){const activity=s.activities.find(x=>x.id===galleryNode.dataset.pmxGallery);const photo=ev.target.closest('[data-pmx-gallery-photo]');if(photo){const record=galleryNode._pmGallery?.items.find(p=>p.id===photo.dataset.pmxGalleryPhoto);if(record)global.Solar91PhotoEvidence?.open(withCheckpoint(record,activity));return;}if(activity&&ev.target.closest('[data-pmx-gallery-more],[data-pmx-gallery-retry]')){loadGallery(galleryNode,activity);return;}}
      const recorded=ev.target.closest('[data-pmx-recorded-photos]');if(recorded){
        const open=ev.target.closest('[data-pmx-recorded-photo]');if(open){const photo=recorded._photos?.find(p=>String(p.id)===open.dataset.pmxRecordedPhoto);if(photo)global.Solar91PhotoEvidence?.open(withCheckpoint(photo,recorded._activity));return;}
        if(ev.target.closest('[data-pmx-recorded-more]')){loadRecordedPhotos(recorded);return;}
        const assign=ev.target.closest('[data-pmx-assign-photo]');if(assign){
          const photoId=assign.dataset.pmxAssignPhoto,figure=assign.closest('figure'),select=figure?.querySelector('[data-pmx-assign-checkpoint]'),phase=figure?.querySelector('[data-pmx-assign-phase]')?.value||null,itemId=select?.value,activity=recorded._activity;
          if(!activity||!itemId){global.Solar91PortalToast?.info('Choose a checkpoint','Select the checklist point that this photo belongs to.');return;}
          assign.disabled=true;assign.textContent='Assigning…';
          api().request('/api/photos/'+encodeURIComponent(photoId)+'/checkpoint',{method:'PATCH',body:{activity_id:activity.id,checklist_item_id:itemId,phase}}).then(()=>{
            recorded._photos=[];recorded._cursor=null;loadRecordedPhotos(recorded);global.Solar91PortalToast?.success('Photo linked','The photo is now shown under its selected checkpoint.');
          }).catch(err=>{assign.disabled=false;assign.textContent='Assign photo';global.Solar91PortalToast?.error('Photo not linked',err?.message||'Try again.');});return;
        }
      }
      const photoBtn=ev.target.closest('[data-pmx-photo-btn],[data-pmx-retake],[data-pmx-photo-pick]');
      if(photoBtn&&!photoBtn.disabled){
        const {activityId,plantId,itemId,phase,slot}=photoBtn.dataset;
        const form=photoBtn.closest('form'),a=s.activities.find(x=>x.id===activityId);
        if(!form||!a||s.saving||s.photoBusy)return;
        const picking=photoBtn.hasAttribute('data-pmx-photo-pick');
        const existing=itemId&&pointSlot(a,itemId,phase,slot), retake=photoBtn.hasAttribute('data-pmx-retake');
        // The gallery picker is always an add-or-replace action, never a "view": that is the
        // plain button's job, right beside it, for the same slot.
        if(existing&&!retake&&!picking&&!s.photoPending?.has(activityId)){if(existing.photo_id){api().request('/api/photos/'+encodeURIComponent(existing.photo_id)).then(p=>global.Solar91PhotoEvidence?.open(withCheckpoint(p,a))).catch(err=>global.Solar91PortalToast?.error('Photo unavailable',err.message));}else{global.Solar91PortalToast?.info('Saved photo','Open saved evidence to view the photo.');}return;}
        const replacing=retake||(picking&&!!existing);
        if(replacing&&(!existing?.photo_id||!global.confirm(phase==='before'&&pointSlot(a,itemId,'after',1)
          ?'Replace this Before photo? Replacing a Before photo also removes this checkpoint’s saved After photo, which must be captured again.'
          :'Replace this saved checkpoint photo?')))return;
        s.photoPending=s.photoPending||new Map();
        s.photoDrafts=s.photoDrafts||new Map();
        async function send(pending){
          s.photoBusy=true;s.photoUploading=true;s.photoProgress='Preparing photos for upload…';refreshPhotoEvidence(form,a,s);
          try{
            const result=await global.Solar91PhotoEvidence.upload({
              plantId,category:'pm',linkType:'pm',linkId:activityId,
              files:pending.files,submissionId:pending.id,...(pending.itemId?{checklistItemId:pending.itemId,phase:pending.phase,slot:pending.slot,replacePhotoId:pending.replacePhotoId}:{}),
              uploadSource:pending.source||'camera',
              onProgress:progress=>{s.photoProgress=progress.message;refreshPhotoEvidence(form,a,s);}
            });
            if(!result.persisted)throw new Error('Upload not confirmed');
            if(typeof result.pm_photo_count!=="number")throw new Error('Server did not confirm the photo count; retry to reconcile.');
            a.photo_count=result.pm_photo_count;
            if(pending.itemId){
              a.photo_slots=a.photo_slots||[];
              const cleared=new Set((result.cleared_photo_ids||[]).map(String));
              a.photo_slots=a.photo_slots.filter(p=>{
                if(p.item_id!==pending.itemId)return true;
                if(p.photo_id&&(cleared.has(String(p.photo_id))||String(p.photo_id)===String(pending.replacePhotoId)))return false;
                if(p.phase===pending.phase&&Number(p.slot)===pending.slot)return false;
                return !(pending.phase==='before'&&p.phase==='after');
              });
              a.photo_slots.push({item_id:pending.itemId,phase:pending.phase,slot:pending.slot,
                photo_id:result.records?.[0]?.id,at:result.records?.[0]?.uploadedAt||new Date().toISOString()});
            }
            recent.clear();global.Solar91PortalData?.invalidate?.(true);
            s.host.querySelectorAll('[data-pmx-gallery]').forEach(node=>{if(node.dataset.pmxGallery!==a.id)return;node.querySelector('summary').textContent=`View PM Photos (${a.photo_count})`;if(node.open)loadGallery(node,a,true);else delete node._pmGallery;});
            s.photoPending.delete(activityId);s.photoDrafts.delete(activityId);s.host.querySelectorAll("[data-pmx-recorded-photos]").forEach(node=>{if(node.dataset.pmxRecordedPhotos===a.id){node._photos=[];node._cursor=null;loadRecordedPhotos(node);}});
            global.Solar91PortalToast?.success('Photos uploaded',`${a.equipment_id} · ${a.photo_count} captured`);
          }catch(err){
            global.Solar91PortalToast?.error('Photo not saved',err.message||'Reconnect and retry.');
          }finally{s.photoBusy=false;s.photoUploading=false;s.photoProgress='';refreshPhotoEvidence(form,a,s);}
        }
        if(s.photoPending.has(activityId)){send(s.photoPending.get(activityId));return;}
        if(itemId&&s.photoDrafts.get(activityId)?.length){global.Solar91PortalToast?.info("Finish current capture","Confirm or discard pending general photos first.");return;}
        if(!global.Solar91PhotoEvidence){global.Solar91PortalToast?.error('Photo not saved','Photo module unavailable; reload and retry.');return;}
        const saved=Number(a.photo_count)||0;
        s.photoBusy=true;refreshPhotoEvidence(form,a,s);
        (picking
          ? global.Solar91PhotoEvidence.pickFiles({multiple:!itemId,maxFiles:itemId?1:10,accept:'image/*'})
          : global.Solar91PhotoEvidence.capture({
              multiple:!itemId,maxFiles:itemId?1:10,minFiles:itemId?1:Math.max(1,3-saved),
              pendingFiles:itemId?[]:s.photoDrafts.get(activityId)||[]
            })
        ).then(result=>{
          s.photoBusy=false;
          if(!itemId&&result.files.length)s.photoDrafts.set(activityId,result.files);
          else s.photoDrafts.delete(activityId);
          refreshPhotoEvidence(form,a,s);
          if(result.confirmed&&result.files.length){
            const pending={files:result.files,id:global.Solar91PhotoEvidence.submissionId(),itemId,phase,slot:Number(slot),replacePhotoId:replacing?existing.photo_id:undefined,source:picking?'gallery':'camera'};
            s.photoDrafts.delete(activityId);s.photoPending.set(activityId,pending);send(pending);
          }
        }).catch(err=>{
          s.photoBusy=false;refreshPhotoEvidence(form,a,s);
          global.Solar91PortalToast?.error('Photo not saved',err.message||(picking?'The file picker could not be opened.':'Camera could not be opened.'));
        });
        return;
      }
      const b=ev.target.closest('[data-pmx]');if(!b)return;const a=b.dataset.pmx;
      if(a==='kpi-filter'){
        const filter=b.dataset.filter;
        if(filter==='planned')s.plan=s.plan==='planned'?'all':'planned';
        else if(filter==='scheduled'){s.kpiFilter=s.kpiFilter==='scheduled'?'':'scheduled';s.status='';}
        else if(['Approved','Pending approval','Overdue','Locked'].includes(filter)){s.kpiFilter='';s.status=s.status===filter?'':filter;}
        else return;
        render(s);
      }
      else if(a==='plant'){const p=s.data.plants.find(x=>x.site_code===b.dataset.code);if(p){keepPortfolio(s);nav().selectPlantPage(p.site_code,'pm',null,{siteCode:p.site_code,displayName:p.name,plantName:p.name,displayCode:p.site_code},{pmParent:'overview',pmCalendar:true,pmCalendarMonth:s.month,pmCalendarDate:s.selectedDate});toTop();}}
      else if(a==='equipment-detail'){s.matrixPlant=b.dataset.code;s.matrixCat=b.dataset.cat;
        // A matrix cell's status (e.g. "Awaiting review") also drives the Status filter, the
        // same way the KPI cards above the matrix already do -- so this plant+category's
        // detail opens already scoped to the status the box was showing, not just to that one
        // cell in isolation.
        if(b.dataset.status)s.status=b.dataset.status;
        render(s);host.querySelector('.s91pm-matrix-detail')?.scrollIntoView({block:'nearest'});}
      else if(a==='equipment-close'){s.matrixPlant=s.matrixCat='';render(s);}
      else if(a==='calendar')nav().openPMCalendar(s.month,null);
      else if(a==='event'){if(b.dataset.code&&!s.siteCode){const p=s.data.plants.find(x=>x.site_code===b.dataset.code);if(p){keepPortfolio(s);nav().selectPlantPage(p.site_code,'pm',null,{siteCode:p.site_code,displayName:p.name,plantName:p.name,displayCode:p.site_code},{pmParent:'overview',pmCalendar:true,pmCalendarMonth:s.month,pmCalendarEventId:b.dataset.id});toTop();}}else nav().openPMCalendar(s.month,b.dataset.id);}
      else if(a==='back-calendar')nav().closePMCalendar();
      else if(a==='back-plant'){if(s.parent==='plants')nav().selectPlantPage(s.siteCode,'details');else nav().selectView('pm');}
      else if(a==='schedule-editor')openSchedule(s);
      else if(a==='reload')load(s);
      else if(a==='export')exportRows(s);
      else if(a==='prev'||a==='next')changeMonth(s,shift(s.month,a==='prev'?-1:1));
      else if(a==='today')changeMonth(s,s.data.today.slice(0,7));
      else if(a==='clear'){s.query=s.equipment=s.status=s.day=s.selectedDate=s.compliance='';s.plan='all';s.sort='progress';s.kpiFilter='';s.data=null;load(s);}
      else if(a==='clear-date'){changeSelectedDate(s,'');}
      else if(a==='filters-toggle'){s.filtersOpen=!s.filtersOpen;const bar=b.closest(".s91pm-filters");bar.classList.toggle("is-expanded",s.filtersOpen);b.setAttribute("aria-expanded",String(s.filtersOpen));const n=[s.plan!=="all",s.equipment,s.status,s.compliance].filter(Boolean).length;b.textContent=(s.filtersOpen?"Fewer filters":"More filters")+(n?" ("+n+")":"");}
      else if(a==='layout'){s.layout=b.dataset.layout==='cards'?'cards':'matrix';render(s);}
      else if(a==='select'){s.selected=b.dataset.id;s.form='';s.recordedOpen='';s.notice='';render(s);if(global.matchMedia('(max-width: 950px)').matches)host.querySelector('.s91pm-detail')?.scrollIntoView({block:'nearest'});}
      else if(a==='open-recorded'){s.recordedOpen=b.dataset.id||s.selected;render(s);host.querySelector('.s91pm-recorded-modal [aria-label=\"Close recorded checklist\"]')?.focus();}
      else if(a==='close-recorded'){s.recordedOpen='';render(s);host.querySelector('[data-pmx=\"open-recorded\"]')?.focus();}
      else if(a==='expand'){const c=b.dataset.cat;if(c){if(s.open.has(c))s.open.delete(c);else s.open.add(c);render(s);}}
      else if(a==='collapse-all'){s.open.clear();render(s);}
      else if(a==='open-ticket'){
        const code=(s.data.plants.find(p=>p.id===b.dataset.plantId)||{}).site_code||'';
        const ready=global.Solar91Modules?global.Solar91Modules.load(['plants-table','site-issues']):Promise.resolve();
        ready.then(()=>{if(!global.Solar91PortalIssues)throw new Error('Issue register unavailable');nav().selectView('health');global.Solar91PortalIssues.openTicket(b.dataset.ticket,code,'details');})
          .catch(err=>global.Solar91PortalToast?.error('Could not open issue',err?.message||'Try again from Health.'));
      }
      else if(a==='record'||a==='cancel-record'){if(s.photoBusy)return;if(a==='cancel-record'&&(s.photoPending?.size||s.photoDrafts?.size)){if(!global.confirm('Discard photos that have not uploaded?'))return;s.photoPending?.clear();s.photoDrafts?.clear();}s.form=a==='record'?'submit':'';render(s);}
    });
    host.addEventListener('input',ev=>{const state=active,form=ev.target.closest('[data-pmx-submit-form]');if(!state||state.host!==host||!form||!ev.target.closest('[data-pmx-check]'))return;updateChecklistProgress(form,state.activities.find(a=>a.id===state.selected),state);});
    host.addEventListener('change',ev=>{
      const stage=ev.target.closest('[data-pmx-recorded-stage]');if(stage){const node=stage.closest('.s91pm-recorded-modal')?.querySelector('[data-pmx-recorded-photos]');if(node){node._stageFilter=stage.value||'all';renderRecordedPhotos(node);}return;}
      const assignSelect=ev.target.closest('[data-pmx-assign-checkpoint]');if(assignSelect){const button=assignSelect.closest('figure')?.querySelector('[data-pmx-assign-photo]');if(button)button.disabled=!assignSelect.value;return;}
      const state=active,form=ev.target.closest('[data-pmx-submit-form]');if(state&&state.host===host&&form&&ev.target.closest('[data-pmx-check]'))updateChecklistProgress(form,state.activities.find(a=>a.id===state.selected),state);
      const raiseForm=ev.target.closest('[data-pmx-raise-form]');
      if(raiseForm){const n=raiseForm.querySelectorAll('input[name="item"]:checked').length,btnEl=raiseForm.querySelector('[data-pmx-raise-btn]');btnEl.textContent=raiseLabel(n);btnEl.disabled=!n;}
    });
    host.addEventListener('submit',async ev=>{
      const s=active;if(!s||s.host!==host||!ev.target.matches('[data-pmx-raise-form]'))return;ev.preventDefault();if(s.saving)return;
      const form=ev.target,a=s.activities.find(x=>x.id===s.selected);if(!a)return;
      const ids=Array.from(form.querySelectorAll('input[name="item"]:checked')).map(x=>x.value);
      if(!ids.length){global.Solar91PortalToast?.error('Nothing selected','Tick at least one Not OK finding to raise.');return;}
      form.querySelector('.s91pm-form-error')?.remove();
      s.saving=true;Array.from(form.querySelectorAll('button,input')).forEach(x=>x.disabled=true);
      try{
        const saved=await api().request('/api/pm-plan/tracking/'+encodeURIComponent(a.id)+'/raise-issues',{method:'POST',body:{item_ids:ids}});
        recent.clear();global.Solar91PortalIssues?.invalidate?.();global.Solar91PortalData?.invalidate(true);
        const made=saved?.corrective_issues||[],created=made.filter(x=>x.created).length;
        if(active!==s||!routeMatches(s))return;
        s.notice=`${created} site issue${created===1?'':'s'} raised from ${a.equipment_id}${made.length?': '+made.map(x=>x.ticket_no).join(', '):''}.`+(made.length>created?` ${made.length-created} had already been raised.`:'');
        global.Solar91PortalToast?.success(s.notice,`${a.equipment_id} · ${dlabel(a.date)}`);
        global.Solar91PortalNotifications?.refresh();
        await load(s);
      }catch(err){
        const text=err?.message||'Site issues could not be raised.';global.Solar91PortalToast?.error('Site issues not raised',text);
        if(active===s){const node=document.createElement('p');node.className='s91pm-form-error';node.setAttribute('role','alert');node.textContent=text;form.append(node);}
      }finally{s.saving=false;if(form.isConnected)Array.from(form.querySelectorAll('button,input')).forEach(x=>x.disabled=false);}
    });
    host.addEventListener('change',ev=>{const s=active,k=ev.target.dataset.pmxFilter;if(!s||s.host!==host||!k||k==='query')return;if(k==='month')changeMonth(s,ev.target.value);else if(k==='selectedDate')changeSelectedDate(s,ev.target.value);else if(k==='compliance')changeCompliance(s,ev.target.value);else if(k==='pmPlantView'&&s.isAssignee&&!s.siteCode){s.pmPlantView=ev.target.value==='all'?'all':'mine';s.selected='';s.matrixPlant=s.matrixCat='';s.data=null;nav()?.setPMPlantView?.(s.pmPlantView);load(s);}else if(['equipment','status','day','plan','sort'].includes(k)){s[k]=ev.target.value;render(s);}});
    host.addEventListener('input',ev=>{const s=active;if(!s||s.host!==host||ev.target.dataset.pmxFilter!=='query')return;const pos=ev.target.selectionStart;s.query=ev.target.value;render(s);const q=host.querySelector('[data-pmx-filter="query"]');q?.focus();try{q?.setSelectionRange(pos,pos);}catch(_){}});
    host.addEventListener('submit',async ev=>{const s=active;if(!s||s.host!==host||!ev.target.matches('[data-pmx-action-form],[data-pmx-submit-form]'))return;ev.preventDefault();if(s.saving)return;
      const form=ev.target, a=s.activities.find(x=>x.id===s.selected);if(!a)return;
      const submit=form.matches('[data-pmx-submit-form]');
      if(submit&&(s.photoBusy||s.photoPending?.size)){global.Solar91PortalToast?.error('Photo upload incomplete','Wait for the upload or retry before submitting.');return;}
      if(submit&&s.photoDrafts?.get(a.id)?.length){global.Solar91PortalToast?.error('PM photos not uploaded','Continue photo capture to confirm and upload, or remove pending photos before submitting.');return;}
      if(submit&&!requiredPhotosComplete(a,form)){const stats=photoEvidenceStats(a,form);global.Solar91PortalToast?.error('PM photos required',`${stats.captured} of ${stats.required} required checkpoint photos are captured. Complete every required photo set before submitting.`);return;}
      if(submit&&!a.can_submit){
        // The checklist was opened to be read, not recorded. Nothing is sent; the server would
        // refuse it in any case, and a refusal must never look like a saved entry.
        global.Solar91PortalToast?.info('Preview only','This checklist is not open to you for recording, so nothing was saved.');
        return;
      }
      const fd=new FormData(form), action=submit?'submit':ev.submitter?.value;
      if(!action)return;
      // Approve PM is the one button here that acts on a single press: its reason field is
      // optional, and the press counts the activity as completed and moves the month's
      // sequence on. So it asks first. Return and "Approve returned as-is" are not asked
      // about -- each already makes you type a reason, which no mis-click gets past.
      // Un-approving asks because the answer carries something worth reading at that
      // moment: nothing recorded is lost.
      const confirmText={
        approve:'Approve this PM record?\n\n'+a.equipment_id+' · '+dlabel(a.date)+'\n\nIt is counted as completed once approved.',
        unapprove:'Withdraw the approval of this PM?\n\n'+a.equipment_id+' · '+dlabel(a.date)+'\n\nIt goes back to the approval queue. Nothing recorded is deleted.'
      }[action];
      if(confirmText&&!global.confirm(confirmText))return;
      const payload={action,reason:String(fd.get('reason')||'')};
      if(submit){
        payload.inspected_on=fd.get('inspected_on');
        let invalidReading=false;
        payload.checks=a.checks.map((task,i)=>{
          const measurements=[];
          for(let j=0;j<6;j++){
            const value=String(fd.get(`mv${i}_${j}`)||'').trim(),unit=String(fd.get(`mu${i}_${j}`)||''),context=String(fd.get(`mc${i}_${j}`)||'').trim();
            if(!value&&!unit&&!context)continue;
            if(!value||!unit||!Number.isFinite(Number(value))){invalidReading=true;form.querySelector(`[data-pmx-measure="${i}"]`).open=true;continue;}
            measurements.push({value:Number(value),unit,context});
          }
          const item_id=a.checklistItemIds?.[i];
          return {result:fd.get('result'+i),note:String(fd.get('note'+i)||''),...(item_id?{item_id}:{}),measurements};
        });
        const missingBefore=[],missingAfter=[];
        payload.checks.forEach((c,i)=>{if(c.result==='N/A')return;const id=c.item_id;if(!phaseComplete(a,id,'before'))missingBefore.push(i+1);if(c.result==='OK'&&!phaseComplete(a,id,'after'))missingAfter.push(i+1);});
        // Same rule as the server: a waived PM date submits without its checkpoint photos. The
        // engineer is told what is going on record, because this is the one screen where that
        // is still their decision to reconsider.
        if((missingBefore.length||missingAfter.length)&&photosWaived(a)){
          const gaps=[missingBefore.length?'Before: '+missingBefore.join(', '):'',missingAfter.length?'After: '+missingAfter.join(', '):''].filter(Boolean).join(' · ');
          if(!global.confirm('This PM date is waived, so this record will be submitted without these photos ('+gaps+').\n\nIt will be logged as submitted without checkpoint photos. Continue?'))return;
        }else if(missingBefore.length||missingAfter.length){global.Solar91PortalToast?.error('Checkpoint evidence required',[missingBefore.length?'Before: '+missingBefore.join(', '):'',missingAfter.length?'After: '+missingAfter.join(', '):''].filter(Boolean).join(' · '));return;}
        if(invalidReading){global.Solar91PortalToast?.error('Incomplete measurement','Enter both a numeric value and unit, or clear the optional reading.');return;}
      }
      const errNode=document.createElement('p');errNode.className='s91pm-form-error';errNode.setAttribute('role','alert');form.querySelector('.s91pm-form-error')?.remove();
      s.saving=true;Array.from(form.querySelectorAll('button')).forEach(b=>b.disabled=true);
      try{const saved=await api().request('/api/pm-plan/tracking/'+encodeURIComponent(a.id)+'/action',{method:'POST',body:payload});recent.clear();global.Solar91PortalData?.invalidate?.(true);if(submit)global.Solar91Drafts?.clear('pm-checklist:'+a.id);if(active!==s||!routeMatches(s))return;s.form='';      s.notice=submit&&saved.status==='Approved'?'PM recorded and approved.':({submit:'Checklist submitted for O&M Head or plant PM Assignee approval.',approve:'PM approved. Sequence recalculated.',approve_returned:'Returned PM approved as-is. The original submission and return history are preserved.',unapprove:'Approval withdrawn. The record is back in the approval queue, unchanged.',return:'PM returned for correction.',request:'Permission requested.',grant:'Permission granted for this activity only.',deny:'Permission denied.'}[action]);
      const faults=submit?payload.checks.filter(c=>c.result==='Not OK').length:0;
      if(faults)s.notice+=` ${faults} Not OK finding${faults===1?' was':'s were'} sent to the plant's PM Assignee to review and raise as site issues.`;
      global.Solar91PortalToast?.success(s.notice,`${a.equipment_id} · ${dlabel(a.date)}`);
      global.Solar91PortalNotifications?.refresh();
      await load(s);}
      catch(err){const text=err?.message||'Action could not be saved.';global.Solar91PortalToast?.error('PM action not saved',text);if(active===s){errNode.textContent=text;form.append(errNode);}}
      finally{s.saving=false;Array.from(form.querySelectorAll('button')).forEach(b=>b.disabled=false);}
    });
  }
  function show(host,opts={}){if(!host)return;const month=monthKey(opts.initialMonth)||rememberedMonth||todayMonth();rememberedMonth=month;const siteCode=opts.siteCode||null;const prefill=opts.prefill||null;if(prefill&&global.Solar91PMPrefill)global.Solar91PMPrefill=null;const currentUser=api()?.currentUser?.();const isAssignee=roleName(currentUser)==="Assignee";const s={host,siteCode,parent:opts.parent||'overview',view:opts.calendar?'calendar':'overview',calendarParent:opts.calendarParent==='overview'?'overview':'plant',pmPlantView:isAssignee&&opts.pmPlantView==="all"?"all":"mine",isAssignee,month,selected:opts.eventId||'',form:'',recordedOpen:'',query:'',status:prefill?.status||'',equipment:'',day:dateKey(opts.initialDate,month),selectedDate:prefill?.date||'',compliance:'',plan:'all',sort:'progress',kpiFilter:'',layout:'matrix',filtersOpen:false,open:new Set(),loading:true,error:'',notice:'',saving:false,token:0};if(prefill?.status==='Approved')s.status='Approved';if(prefill?.status==='Awaiting review')s.status='Pending approval';if(prefill?.status==='Overdue')s.status='Overdue';if(!siteCode&&!opts.calendar&&!prefill)takePortfolio(s);const cached=recent.get(cacheKey(s));if(cached&&Date.now()-cached.at<60000){s.data=cached.data;s.loading=false;s.isAssignee=s.data.role==="Assignee";if(!s.isAssignee)s.pmPlantView="all";enrich(s);}active=s;wire(host);if(s.data){render(s);planPoll(s);}else load(s);}
  function resume(){if(active&&visible(active)&&!busy(active)&&!active.loading&&global.navigator?.onLine!==false)load(active,true);}
  document.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&active?.recordedOpen&&!document.querySelector('.ep-photo-viewer,.ep-camera-capture[open]')){active.recordedOpen='';render(active);return;}if(ev.key==='Escape'&&active&&active.form==='submit'&&!active.saving&&!active.photoBusy&&!document.querySelector('.ep-photo-viewer,.ep-camera-capture[open]')){if(active.photoPending?.size||active.photoDrafts?.size)return;active.form='';render(active);}});
  document.addEventListener('portal:data-invalidated',()=>{recent.clear();});
  document.addEventListener('portal:route-changed',()=>{if(active&&!routeMatches(active)){clearTimeout(pollTimer);active=null;}});
  document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')resume();else clearTimeout(pollTimer);});
  global.addEventListener('online',resume);
  global.Solar91PMTracking={show};
}(window));