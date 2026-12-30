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
  const ALL = [...LEADS, ...HIRE];

  const NEW_ON_RUN = [
    P({name: "Hannah Brooks", title: "CEO", company: "Ridgeway Books", domain: "ridgewaybooks.example", hq: "Nashville, TN", employees: 70,
      what_they_do: "Bookkeeping software for multi entity companies.", shows: 1,
      evidence: [{label: "Guest on Scale Stories: Multi entity accounting done right", url: "#"}],
      fit_note: "Founder led sales into finance leaders; just raised a Series A.",
      r: why(1.0, 0.8, 0.6, 0.8, 0.4, 0.2, 4.8, "Accounting SaaS, CEO (AI: 8/10)"), age: 0}),
    P({name: "Owen Patel", title: "VP Sales", company: "Linden Pay", domain: "lindenpay.example", hq: "Phoenix, AZ", employees: 110,
      what_they_do: "B2B payments for distributors.", events: 1,
      evidence: [{label: "Panel at Payments Week: Selling to the CFO", url: "#"}],
      signal: "Speaker hiring", imported: {job_title: "Sales Development Representative", job_posted: "3 days ago", job_url: "#"},
      fit_note: "Hiring SDRs while speaking about the CFO buyer: pipeline is on the agenda.",
      r: why(1.0, 0.8, 0.6, 0.8, 0.4, 0.3, 5.4, "Payments, sales leader (AI: 9/10)"), age: 0}),
    P({name: "Chloe Martin", title: "Co founder", company: "Petalgrid", domain: "petalgrid.example", hq: "Portland, OR", employees: 45,
      what_they_do: "Budget planning for nonprofits and schools.", posts: 2,
      evidence: [{label: "Article: Budgets people actually read", url: "#"}],
      fit_note: "Strong public voice, but sells to nonprofits rather than companies.",
      r: why(0.6, 0.8, 0.6, 0.2, 0.4, 0.3, 3.0, "Nonprofit buyer, weaker fit (AI: 5/10)"), age: 0}),
  ];

  const tabOf = l => l.status;
  function counts() {
    const c = {};
    for (const l of ALL) {
      const lane = l.source === "companies" ? "companies" : l.lane, st = tabOf(l);
      c[lane] = c[lane] || {}; c[lane][st] = (c[lane][st] || 0) + 1;
      if (lane === "podcast" && l.signal === "Speaker hiring") { c.speakerhiring = c.speakerhiring || {}; c.speakerhiring[st] = (c.speakerhiring[st] || 0) + 1; }
    }
    return c;
  }
  const CLIENT = () => ({id: "demo", name: "Demo", website: "", last_run: d(0), contacted: ALL.filter(l => l.status === "contacted").length,
    running: RUN.running, side_running: false, counts: counts(),
    icp: {summary: "Example client: B2B software companies selling to finance teams at mid market firms, with a leader who is happy to be the face.",
      target_podcast: 50, target_hiring: 50, presets: {}, hiring_roles: ["enterprise account executive", "content marketing manager"],
      watch_companies: [], countries: ["us", "ca"]},
    instantly: {has_key: false, key_hint: "", podcast_campaign: "", hiring_campaign: "", test_campaign: "", test_email: ""}});

  const RUN = {running: false, started: 0, lines: [], lane: ""};
  const SCRIPT = {
    podcast: ["Reading the ICP: B2B software selling to finance teams", "Searching Apple Podcasts and podcast feeds for guests in the ICP",
      "Found 214 episodes from the last 90 days, reading guest names", "Searching event speaker pages (finance tech, SaaS growth events)",
      "Checking each company website and size", "AI fit check against the ICP", "Checking careers pages for live jobs in the client's hiring roles",
      "Done. New: 3 podcast guests and speakers (1 Speaker hiring)"],
    hiring: ["Pulling job ads for: enterprise account executive, content marketing manager", "Free job boards gave 38 companies",
      "Checking company websites and size", "AI fit check against the ICP", "Done. New: 0 hiring companies (the demo keeps its list fixed)"],
    companies: ["Searching directories and exhibitor lists for companies in the ICP", "Found 61 candidate companies", "Checking websites and size",
      "AI fit check against the ICP", "Next: looking for speakers and podcast guests at these companies and checking who is hiring",
      "Done. New: 3 podcast guests and speakers (1 Speaker hiring)"]};
  const stamp = () => new Date().toTimeString().slice(0, 8);

  function runState() {
    if (RUN.running) {
      const steps = SCRIPT[RUN.lane] || SCRIPT.podcast;
      const k = Math.min(steps.length, Math.floor((Date.now() - RUN.started) / 1400) + 1);
      while (RUN.lines.length < k) RUN.lines.push(stamp() + " " + steps[RUN.lines.length]);
      if (k >= steps.length) {
        RUN.running = false;
        if (RUN.lane !== "hiring") for (const l of NEW_ON_RUN.splice(0).reverse()) ALL.unshift(l);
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
      const lanes = (opts.json || {}).lanes || ["podcast"];
      Object.assign(RUN, {running: true, started: Date.now(), lines: [], lane: lanes[0]});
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
