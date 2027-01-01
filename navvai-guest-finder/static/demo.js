// Demo mode for client presentations (dg, 30 Dec 2026). Opened at /demo.
// Nothing here talks to the server: every call the page makes is answered from the made up data below, so no real
// client, lead or person is ever shown, and nothing is searched, emailed or sent. All people and companies are
// invented, and their websites use the reserved .example domain so none of them points at a real business.
(function () {
  const path = location.pathname.replace(/\/+$/, "");
  window.GF_DEMO = path === "/demo";
  if (!window.GF_DEMO) return;

  const today = new Date();
  const d = n => new Date(today.getTime() - n * 86400000).toISOString();
  const why = (ind, sen, size, deal, ctry, reach, fit, note) => [
    {label: "Industry", points: ind, max: 1.0, note: "Mentions B2B software, finance teams"},
    {label: "Seniority", points: sen, max: 0.8, note: sen ? "A title you want" : "Not one of your titles"},
    {label: "Company size", points: size, max: 0.6, note: "Inside your range"},
    {label: "Sells big deals to businesses", points: deal, max: 0.8, note: "Big business deals to senior buyers"},
    {label: "Country", points: ctry, max: 0.4, note: "Based in US"},
    {label: "Reason to reach out", points: reach, max: 0.4, note: "Recent show or event"},
    {label: "Matches the ICP", points: fit, max: 6.0, note: note}];
  const sum = r => Math.round(r.reduce((a, x) => a + x.points, 0) * 10) / 10;
  const band = s => s >= 9 ? "Excellent fit" : s >= 8 ? "Strong fit" : s >= 7 ? "Good fit" : s >= 6 ? "Possible fit" : "Below 6";
  let n = 0;
  const P = (o) => {
    const r = o.r; const score = sum(r);
    return Object.assign({key: "demo" + (++n), lane: "podcast", status: "new", first_seen: d(o.age || 1), score, band: band(score),
      score_reasons: r, country: "US"}, o, {r: undefined});
  };

  const LEADS = [
    P({name: "Maya Ellison", title: "Co founder and CEO", company: "Ledgerline", domain: "ledgerline.example", hq: "Austin, TX", employees: 85,
      what_they_do: "Close and reconciliation software for mid market finance teams.", shows: 2,
      evidence: [{label: "Guest on The Finance Stack: Why month end still takes ten days", url: "#"}],
      fit_note: "Sells to CFOs at 200 to 2,000 staff companies, the exact buyer, and talks openly about long sales cycles.",
      signal: "Speaker hiring", imported: {job_title: "Enterprise Account Executive", job_posted: "12 days ago", job_url: "#"},
      r: why(1.0, 0.8, 0.6, 0.8, 0.4, 0.4, 5.4, "B2B finance software, CEO buyer, strong fit (AI: 9/10)")}),
    P({name: "Daniel Okafor", title: "Chief Revenue Officer", company: "Northwind Payroll", domain: "northwindpayroll.example", hq: "Chicago, IL", employees: 140,
      what_they_do: "Payroll and benefits platform for multi state employers.", events: 1,
      evidence: [{label: "Panel at SaaS Growth Summit: Selling to finance, not HR", url: "#"}],
      fit_note: "Runs a 20 person sales team selling six figure contracts; spoke about pipeline gaps in Q4.",
      r: why(1.0, 0.8, 0.6, 0.8, 0.4, 0.3, 4.8, "Payroll SaaS, CRO, good fit (AI: 8/10)"), age: 2}),
    P({name: "Priya Raman", title: "VP Marketing", company: "Brightvault", domain: "brightvault.example", hq: "Boston, MA", employees: 60,
      what_they_do: "Spend management for growing companies.", posts: 3, shows: 1,
      evidence: [{label: "Bylined article: The end of the gated ebook", url: "#"}],
      fit_note: "Writes weekly about demand generation for finance buyers; already a public voice.",
      r: why(1.0, 0.8, 0.6, 0.8, 0.4, 0.4, 4.2, "Spend management, marketing lead (AI: 7/10)")}),
    P({name: "Tom Harlow", title: "Founder", company: "Quillmark Analytics", domain: "quillmark.example", hq: "Denver, CO", employees: 35,
      what_they_do: "Forecasting tools for FP&A teams.", shows: 1,
      evidence: [{label: "Guest on Operators Unfiltered: Building forecasting for humans", url: "#"}],
      fit_note: "Small but fast growing; founder led sales to finance directors.", status: "ready",
      contacts: [{name: "Tom Harlow", title: "Founder", email: "tom@quillmark.example", provider: "verified",
        draft: {subject: "A podcast invite + your forecasting episode",
          body: "Hi Tom,\n\nWe'd love to have you on our show.\n\nI listened to your episode on building forecasting for humans, and the point about finance teams ignoring models they can't explain stayed with me.\n\nRecent guests include leaders from fast growing finance software companies.\n\nOpen to a quick call next week?\n\nBest,\nThe host"}}],
      r: why(1.0, 0.8, 0.6, 0.5, 0.4, 0.2, 4.2, "FP&A software, founder (AI: 7/10)"), age: 3}),
    P({name: "Rachel Ng", title: "CTO", company: "Fernhill Billing", domain: "fernhillbilling.example", hq: "Seattle, WA", employees: 210,
      what_they_do: "Usage based billing for SaaS companies.", events: 2,
      evidence: [{label: "Talk at FinOps Live: Billing without spreadsheets", url: "#"}],
      fit_note: "Product led company moving up market; CTO sits in on enterprise deals.",
      signal: "Speaker hiring", imported: {job_title: "Head of Partnerships", job_posted: "5 days ago", job_url: "#"},
      r: why(1.0, 0.8, 0.6, 0.8, 0.4, 0.4, 4.8, "Billing SaaS, technical buyer (AI: 8/10)"), age: 1}),
    P({name: "Luis Cardenas", title: "Head of Sales", company: "Harborview Treasury", domain: "harborviewtreasury.example", hq: "Miami, FL", employees: 95,
      what_they_do: "Cash management software for mid sized companies.", shows: 1,
      evidence: [{label: "Guest on Revenue Rooms: Selling to treasurers", url: "#"}],
      r: why(0.8, 0.8, 0.6, 0.8, 0.4, 0.2, 3.6, "Treasury software, sales lead (AI: 6/10)"), status: "contacted", age: 9}),
    P({name: "Grace Whitfield", title: "Managing Director", company: "Oakbridge Advisory", domain: "oakbridge.example", hq: "Toronto, ON", country: "CA", employees: 40,
      what_they_do: "Finance transformation consultancy.", events: 1,
      evidence: [{label: "Keynote at CFO Forum Toronto", url: "#"}],
      r: why(0.6, 0.8, 0.6, 0.5, 0.0, 0.3, 2.4, "Consultancy rather than software (AI: 4/10)"), age: 4}),
    P({name: "Ben Asher", title: "Product Manager", company: "Tallyroot", domain: "tallyroot.example", hq: "Raleigh, NC", employees: 30,
      what_they_do: "Expense approvals for small businesses.", posts: 1,
      evidence: [{label: "Blog post: What we learned shipping approvals", url: "#"}],
      r: why(0.8, 0.0, 0.6, 0.2, 0.4, 0.1, 3.0, "Too junior and too small (AI: 5/10)"), status: "skipped", age: 6}),
  ];
  const HIRE = [
    {key: "demoh1", lane: "hiring", source: "hiring", company: "Clearpath Ledger", domain: "clearpathledger.example", hq: "Atlanta, GA", employees: 120,
      what_they_do: "Accounts payable automation for mid market companies.", invite: ["ceo", "sales"], hiring_for: "Enterprise Account Executive", open_roles: 3,
      evidence: [{label: "Job ad", url: "#"}], fit_note: "Three sales roles open at once: they are building pipeline now.", status: "new", first_seen: d(1), country: "US"},
    {key: "demoh2", lane: "hiring", source: "hiring", company: "Summit Close", domain: "summitclose.example", hq: "Dallas, TX", employees: 75,
      what_they_do: "Audit readiness software for finance teams.", invite: ["ceo", "marketing"], hiring_for: "Content Marketing Manager", open_roles: 1,
      evidence: [{label: "Job ad", url: "#"}], fit_note: "First marketing hire: a show gives them content from day one.", status: "new", first_seen: d(2), country: "US"},
    {key: "demoh3", lane: "hiring", source: "companies", company: "Maplestone Systems", domain: "maplestone.example", hq: "Minneapolis, MN", employees: 160,
      what_they_do: "Revenue recognition software.", invite: ["ceo", "sales"], evidence: [{label: "Exhibitor list, Finance Tech Expo 2027", url: "#"}],
      fit_note: "Exhibiting at the year's main finance tech show; sells to controllers.", status: "new", first_seen: d(1), country: "US"},
  ];
  [...HIRE].forEach(h => { const r = why(1.0, 0.8, 0.6, 0.8, 0.4, 0.3, 4.2, "Fits the ICP (AI: 7/10)"); h.score_reasons = r; h.score = sum(r); h.band = band(h.score); });
  // the demo starts empty: press a Find button and the leads appear (dg, 31 Dec 2026)
  const ALL = [];
  void LEADS; void HIRE;


  // made up leads for a run, as many as were asked for (dg, 30 Dec 2026: asked for 20, the demo gave 3)
  const FIRST = ["Alex", "Jordan", "Sam", "Taylor", "Morgan", "Casey", "Riley", "Jamie", "Avery", "Quinn", "Harper", "Rowan",
    "Elena", "Marcus", "Nadia", "Victor", "Imani", "Felix", "Sofia", "Isaac", "Leah", "Arjun", "Mei", "Caleb", "Zara", "Omar",
    "Lucia", "Ethan", "Grace", "Noah", "Ivy", "Theo", "Ruby", "Kai", "Nina", "Hugo", "Ada", "Miles", "Clara", "Dev"];
  const LAST = ["Hart", "Lowell", "Reyes", "Banerjee", "Kowalski", "Mercer", "Odum", "Lindqvist", "Ferreira", "Nakamura",
    "Ashby", "Delacroix", "Brennan", "Castillo", "Whitaker", "Iyer", "Sorensen", "Abara", "Holt", "Vance", "Moreau", "Quigley",
    "Tanaka", "Ellery", "Rhodes", "Okonkwo", "Galloway", "Pruitt", "Sato", "Winslow"];
  const CO_A = ["Cedar", "Beacon", "Granite", "Harbor", "Lumen", "Juniper", "Atlas", "Copper", "Silverline", "Bluefin", "Keystone",
    "Northstar", "Orchard", "Pinecrest", "Redwood", "Tidewater", "Westbrook", "Ironleaf", "Foxglove", "Sablewood", "Brightwater",
    "Highmark", "Larkspur", "Meridian", "Stonegate", "Willowmere", "Ashgrove", "Clearwell", "Driftwood", "Evergold"];
  const CO_B = ["Ledger", "Books", "Pay", "Finance", "Close", "Billing", "Treasury", "Spend", "Analytics", "Audit", "Forecast",
    "Revenue", "Payroll", "Capital Tools", "Reconcile"];
  const WHAT = ["Close and reconciliation software for mid market finance teams.", "Spend management for growing companies.",
    "Usage based billing for SaaS companies.", "Accounts payable automation for multi entity firms.",
    "Forecasting and planning tools for FP&A teams.", "Revenue recognition software for subscription businesses.",
    "Treasury and cash visibility for mid sized companies.", "Payroll and benefits platform for multi state employers.",
    "Audit readiness software for controllers.", "B2B payments for distributors and wholesalers."];
  const TITLES = ["CEO", "Co founder and CEO", "Founder", "Chief Revenue Officer", "VP Sales", "VP Marketing", "Head of Partnerships",
    "CTO", "Chief Product Officer", "President", "Head of Growth", "Managing Director"];
  const CITIES = ["Austin, TX", "Chicago, IL", "Boston, MA", "Denver, CO", "Seattle, WA", "Atlanta, GA", "Nashville, TN",
    "Raleigh, NC", "Phoenix, AZ", "Salt Lake City, UT", "Columbus, OH", "Minneapolis, MN", "San Diego, CA", "Toronto, ON"];
  const SHOWS = ["The Finance Stack", "Operators Unfiltered", "Revenue Rooms", "Scale Stories", "The CFO Desk", "SaaS After Hours",
    "Growth Ledger", "Founders in Finance"];
  const EVENTS = ["SaaS Growth Summit", "FinOps Live", "CFO Forum", "Payments Week", "Finance Tech Expo", "Mid Market Leaders Day"];
  const TOPICS = ["why month end still takes ten days", "selling to the CFO", "building pipeline without cold calls",
    "moving up market", "pricing for finance buyers", "the first ten enterprise customers", "hiring the first sales team",
    "what finance teams actually buy"];
  const JOBS = ["Enterprise Account Executive", "Content Marketing Manager", "Sales Development Representative", "Head of Partnerships",
    "Demand Generation Manager"];
  let seed = 7;
  const rnd = () => (seed = (seed * 9301 + 49297) % 233280) / 233280;
  const pick = a => a[Math.floor(rnd() * a.length)];
  const used = new Set(ALL.map(l => l.company));
  function company() {
    for (let i = 0; i < 50; i++) {
      const c = pick(CO_A) + " " + pick(CO_B);
      if (!used.has(c)) { used.add(c); return c; }
    }
    const c = pick(CO_A) + " " + pick(CO_B) + " " + (used.size + 1); used.add(c); return c;
  }
  const dom = c => c.toLowerCase().replace(/[^a-z0-9]+/g, "") + ".example";
  function genPerson(sh) {
    const co = company(), kind = rnd(), title = pick(TITLES), topic = pick(TOPICS);
    const fit = 6 + Math.floor(rnd() * 4);  // runs keep good fits, so mostly 6 to 9 out of 10
    const city = pick(CITIES);
    const o = {name: pick(FIRST) + " " + pick(LAST), title, company: co, domain: dom(co), hq: city, country: city.endsWith("ON") ? "CA" : "US",
      employees: 30 + Math.floor(rnd() * 250), what_they_do: pick(WHAT), age: 0,
      fit_note: `Sells to finance leaders at mid market companies; ${title.toLowerCase().includes("ceo") || title.includes("Founder") ? "the founder still leads big deals" : "owns the number for new business"}.`,
      r: why(1.0, 0.8, 0.6, 0.8, 0.4, 0.3, fit * 0.6, `Finance software, ${title} (AI: ${fit}/10)`)};
    if (kind < 0.45) { o.shows = 1; o.evidence = [{label: `Guest on ${pick(SHOWS)}: ${topic}`, url: "#"}]; }
    else if (kind < 0.85) { o.events = 1; o.evidence = [{label: `Speaker at ${pick(EVENTS)}: ${topic}`, url: "#"}]; }
    else { o.posts = 1 + Math.floor(rnd() * 3); o.evidence = [{label: `Article: ${topic}`, url: "#"}]; }
    const fn = o.name.split(" ")[0].toLowerCase();
    o.contacts = [{name: o.name, title, email: `${fn}@${o.domain}`, provider: "verified"}];
    if (sh || rnd() < 0.2) { o.signal = "Speaker hiring"; o.imported = {job_title: pick(JOBS), job_posted: (2 + Math.floor(rnd() * 20)) + " days ago", job_url: "#"}; }
    return P(o);
  }
  function genCompany(source) {
    const co = company(), fit = 6 + Math.floor(rnd() * 4), city = pick(CITIES), job = pick(JOBS);
    const first1 = pick(FIRST), last1 = pick(LAST), first2 = pick(FIRST), last2 = pick(LAST), dm = dom(co);
    const second = source === "companies" ? pick(["VP Sales", "Head of Partnerships", "Chief Revenue Officer"])
      : (/marketing|demand|content/i.test(job) ? "VP Marketing" : "VP Sales");
    const contacts = [
      {name: `${first1} ${last1}`, title: "CEO", email: `${first1.toLowerCase()}@${dm}`, provider: "verified"},
      {name: `${first2} ${last2}`, title: second, email: `${first2.toLowerCase()}.${last2.toLowerCase()}@${dm}`, provider: "verified"}];
    const r = why(1.0, 0.8, 0.6, 0.8, 0.4, 0.3, fit * 0.6, `Fits the ICP (AI: ${fit}/10)`);
    const score = sum(r);
    return {key: "demo" + (++n), lane: "hiring", source, company: co, domain: dom(co), hq: city, country: "US",
      employees: 40 + Math.floor(rnd() * 250), what_they_do: pick(WHAT), invite: ["ceo", source === "companies" ? "sales" : "sales"],
      hiring_for: source === "hiring" ? job : undefined, open_roles: source === "hiring" ? 1 + Math.floor(rnd() * 3) : undefined,
      evidence: [{label: source === "hiring" ? "Job ad" : `Exhibitor list, ${pick(EVENTS)} 2027`, url: "#"}],
      fit_note: source === "hiring" ? `Hiring a ${job.toLowerCase()} now, so growth is on the agenda.` : "Exhibiting at a finance tech show and selling to controllers.",
      status: "new", first_seen: d(0), score, band: band(score), score_reasons: r, contacts};
  }
  // exactly the number picked, in the list that card fills (dg, 31 Dec 2026)
  const SIG = {funding: "Raised funding", tradeshow: "Exhibiting or sponsoring at a trade show", acquisition: "Bought a company",
    new_market: "Entering a new market", launch: "Product launch", breach: "Reported a data breach",
    deal_hiring: "Hiring for deal work", deal_services: "New deal services practice",
    rollup: "Roll up in water and pump distribution", quiet_podcast: "Company podcast gone quiet"};
  const SIG_EVENT = {
    funding: () => `Raised a $${4 + Math.floor(rnd() * 40)}M Series ${pick(["A", "B", "B", "C"])}`,
    tradeshow: () => `Exhibiting at ${pick(EVENTS)} 2027`,
    acquisition: () => `Bought ${pick(CO_A)} ${pick(["Systems", "Software", "Analytics", "Partners"])}`,
    new_market: () => `Opened a new office in ${pick(["Dallas", "Toronto", "Atlanta", "Denver", "Chicago", "London"])}`,
    launch: () => `Launched ${pick(["an AI close assistant", "a new forecasting product", "a payments API", "a partner portal"])}`,
    breach: () => "Disclosed a data breach affecting customer records",
    deal_hiring: () => "Hiring a Quality of Earnings manager",
    deal_services: () => "Launched a transaction advisory practice",
    rollup: () => `Joined a national water distribution platform`,
    quiet_podcast: () => `Company podcast quiet for ${2 + Math.floor(rnd() * 8)} months`};
  function makeRun(card, amount, kinds) {
    if (card === "signals") {
      const k = Math.max(1, Math.min(1000, +amount || 20)), ks = (kinds && kinds.length) ? kinds : ["funding"], out = [];
      for (let i = 0; i < k; i++) {
        const c = genCompany("companies"), kind = ks[i % ks.length], ev = SIG_EVENT[kind]();
        Object.assign(c, {signal_kind: kind, signal_label: SIG[kind], signal_event: ev,
          evidence: [{label: ev + ` (${pick(["TechCrunch", "Business Wire", "Local news", "PR Newswire", "Trade press"])}, ${1 + Math.floor(rnd() * 25)} days ago)`, url: "#"}],
          fit_note: "The signal means they are spending and building right now: a good time for a podcast invite."});
        out.push(c);
      }
      return out;
    }
    const k = Math.max(1, Math.min(1000, +amount || 20));
    const out = [];
    for (let i = 0; i < k; i++) {
      if (card === "podcast") out.push(genPerson(false));
      else if (card === "speakerhiring") out.push(genPerson(true));
      else if (card === "hiring") out.push(genCompany("hiring"));
      else out.push(genCompany("companies"));
    }
    if (card === "podcast") out.forEach(l => { if (l.signal === "Speaker hiring" && rnd() < 0.5) { delete l.signal; delete l.imported; } });
    return out;
  }
  const tabOf = l => l.status;
  function counts() {
    const c = {};
    for (const l of ALL) {
      const lane = l.source === "companies" ? "companies" : l.lane, st = tabOf(l);
      c[lane] = c[lane] || {}; c[lane][st] = (c[lane][st] || 0) + 1;
      if (l.signal_kind) { c.signals = c.signals || {}; c.signals[st] = (c.signals[st] || 0) + 1; }
      if (lane === "podcast" && l.signal === "Speaker hiring") { c.speakerhiring = c.speakerhiring || {}; c.speakerhiring[st] = (c.speakerhiring[st] || 0) + 1; }
    }
    return c;
  }
  let SIGS_ON = ["funding", "tradeshow", "acquisition", "launch"];
  const SIG_SHOWN = Object.fromEntries(["funding", "tradeshow", "acquisition", "new_market", "launch", "quiet_podcast"].map(k => [k, SIG[k]]));
  const CLIENT = () => ({signals: SIGS_ON, signal_kinds: SIG_SHOWN, id: "demo", name: "Demo", website: "", last_run: d(0), contacted: ALL.filter(l => l.status === "contacted").length,
    running: RUN.running, side_running: false, counts: counts(),
    icp: {summary: "Example client: B2B software companies selling to finance teams at mid market firms, with a leader who is happy to be the face.",
      target_podcast: 50, target_hiring: 50, presets: {}, hiring_roles: ["enterprise account executive", "content marketing manager"],
      watch_companies: [], countries: ["us", "ca"]},
    instantly: {has_key: false, key_hint: "", podcast_campaign: "", hiring_campaign: "", test_campaign: "", test_email: ""}});

  const RUN = {running: false, started: 0, lines: [], lane: "", card: "", found: [], steps: []};
  function stepsFor(card, found) {
    const k = found.length, sh = found.filter(l => l.signal === "Speaker hiring").length;
    if (card === "podcast") return ["Reading the ICP: B2B software selling to finance teams",
      "Searching Apple Podcasts and podcast feeds for guests in the ICP", `Found ${k * 9 + 40} episodes from the last 90 days, reading guest names`,
      "Searching event speaker pages (finance tech, SaaS growth events)", "Checking each company website and size", "AI fit check against the ICP",
      `${k} good fits kept, the rest left out`, "Checking careers pages for live jobs in the client's hiring roles",
      `Done. New: ${k} podcast guests and speakers (${sh} of them also Speaker hiring)`];
    if (card === "speakerhiring") return ["Reading the ICP and the client's hiring roles",
      `Searching directories and exhibitor lists: ${k * 4 + 30} companies in the ICP`, "Checking which of them are hiring for the client's roles",
      `${k * 2 + 10} companies hiring, looking for their speakers and podcast guests`, "AI fit check against the ICP",
      `Done. New: ${k} Speaker hiring leads`];
    if (card === "signals") {
      const kinds = [...new Set(found.map(l => l.signal_label))];
      return ["Reading the ICP and the ticked signals", ...kinds.map(t => `Google News: searching for ${t.toLowerCase()}`),
        `${k * 3 + 20} stories read, companies pulled out`, "Checking websites and size", "AI fit check against the ICP",
        "Next: looking for speakers and podcast guests at these companies", `Done. New: ${k} companies with a buying signal`];
    }
    if (card === "hiring") return [`Pulling job ads for: ${JOBS.slice(0, 2).join(", ").toLowerCase()}`, `Job boards and LinkedIn gave ${k * 2 + 12} companies`,
      "Checking company websites and size", "AI fit check against the ICP", `Done. New: ${k} hiring companies`];
    return ["Searching directories and exhibitor lists for companies in the ICP", `Found ${k * 2 + 15} candidate companies`,
      "Checking websites and size", "AI fit check against the ICP", `Done. New: ${k} companies in the ICP`];
  }
  const stamp = () => new Date().toTimeString().slice(0, 8);

  function runState() {
    if (RUN.running) {
      const steps = RUN.steps;
      const k = Math.min(steps.length, Math.floor((Date.now() - RUN.started) / 1300) + 1);
      while (RUN.lines.length < k) RUN.lines.push(stamp() + " " + steps[RUN.lines.length]);
      if (k >= steps.length) {
        RUN.running = false;
        for (const l of RUN.found.slice().reverse()) ALL.unshift(l);
      }
    }
    return {running: RUN.running, log: RUN.lines.slice(), side_running: false, side_log: []};
  }

  function pickLeads(url) {
    const q = new URL(url, location.origin).searchParams;
    const lane = q.get("lane") || "podcast", st = q.get("status") || "new";
    return ALL.filter(l => (lane === "hiring" ? l.lane === "hiring" : l.lane === lane) && (st === "all" || tabOf(l) === st));
  }
  function demoToast(msg) { try { toast(msg); } catch (e) { /* page not ready */ } }

  window.demoApi = async function (path, opts = {}) {
    const m = (opts.method || "GET").toUpperCase();
    await new Promise(r => setTimeout(r, 120));
    if (path === "/api/state") return {clients: [CLIENT()], sources: {apple: true, ai: true, serper: true, podcastindex: true, youtube: true, apify: true, adzuna: true, reed: false, emails: true},
      storage: "disk", alerts: [], alerts_email: false, search_spend: {spent: 0, cap: 150}};
    if (/\/run$/.test(path) && m === "POST") {
      const j = opts.json || {}, lane = (j.lanes || ["podcast"])[0], card = j.card || lane;
      const found = makeRun(card, (j.amounts || {})[lane] || (j.amounts || {}).signals, j.signals);
      if (j.signals) SIGS_ON = j.signals;
      Object.assign(RUN, {running: true, started: Date.now(), lines: [], lane, card, found, steps: stepsFor(card, found)});
      return {started: true};
    }
    if (/\/run$/.test(path)) return runState();
    if (/\/stop$/.test(path)) { RUN.running = false; return {ok: true}; }
    if (/\/leads\?/.test(path)) return {leads: pickLeads(path)};
    if (/\/search\?/.test(path)) {
      const s = (new URL(path, location.origin).searchParams.get("q") || "").toLowerCase();
      return {leads: ALL.filter(l => [l.name, l.company, l.domain].join(" ").toLowerCase().includes(s)), other: []};
    }
    if (/^\/api\/(balances|hook-url|import-url|logs-url|lookup-url)/.test(path)) return {url: "", balances: [], ok: true};
    if (m !== "GET") demoToast("Demo: this button is shown for the walkthrough only. Nothing is searched, sent or saved");
    return {ok: true, started: false, count: 0, leads: [], other: [], checked: 0, dropped: 0};
  };

  // the look: a plain DEMO label, no real client list, nothing that leads out of the demo
  document.addEventListener("DOMContentLoaded", () => {
    document.title = "Guest Finder demo";
    const css = document.createElement("style");
    css.textContent = `#logoutBtn,#demoBtn,#addClientBtn,[data-v="upload"],[data-v="settings"],#login{display:none!important}
      .demotag{background:#FF7300;color:#fff;font-weight:800;letter-spacing:.12em;padding:6px 14px;border-radius:999px;font-size:13px}`;
    document.head.appendChild(css);
    const pill = document.getElementById("livePill");
    if (pill) { const t = document.createElement("span"); t.className = "demotag"; t.textContent = "DEMO"; pill.replaceWith(t); }
  });
})();
