const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { resolve } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function dashboard() {
  const elements = new Map();
  const storage = new Map();
  const create = () => ({
    value: '', checked: false, hidden: false, disabled: false, textContent: '', type: 'select-one',
    innerHTML: '', append() {}, replaceChildren() {}, querySelector() { return { disabled: false }; },
    classList: { toggle() {}, add() {}, remove() {} },
  });
  const context = vm.createContext({
    URL, Date, Map, Set, Number, Object, String, Math, console, setTimeout, clearTimeout,
    document: {
      querySelector(id) { if (!elements.has(id)) elements.set(id, create()); return elements.get(id); },
      createElement: create,
    },
    localStorage: { getItem: (key) => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value) },
  });
  const source = readFileSync(resolve(__dirname, '../frontend/app.js'), 'utf8').replace(/\ninit\(\)\.catch\([\s\S]*$/, '');
  vm.runInContext(source, context);
  vm.runInContext(`state.apiBaseUrl = 'http://localhost:3000'; realRenderFreshness = renderFreshness; renderJobs = () => {}; renderDigest = () => {}; renderSourceQuality = () => {}; renderFreshness = () => {};`, context);
  return { context, elements, run: (code) => vm.runInContext(code, context) };
}

test('numeric provider dates sort in the same units as ISO dates', () => {
  const { run } = dashboard();
  assert.equal(run(`parseSortDate('1770000000')`), run(`parseSortDate('1770000000000')`));
  assert.equal(run(`parseSortDate('1770000000000')`), run(`parseSortDate(new Date(1770000000000).toISOString())`));
});

test('export uses the same search, source, visit and eligibility filters as the feed', () => {
  const { run } = dashboard();
  run(`elements.sourceFilter.value = 'lever'; elements.searchInput.value = 'Terraform'; elements.confirmedOnlyToggle.checked = true; state.queryFoundAfter = '2026-11-13T00:00:00Z';`);
  const jobs = new URL(run(`buildJobsUrl().toString()`));
  const exported = new URL(run(`buildExportUrl().toString()`));
  for (const key of ['search', 'source_type', 'found_after', 'eligible_only', 'confirmed_us_only']) {
    assert.equal(jobs.searchParams.get(key), exported.searchParams.get(key));
  }
  assert.equal(exported.searchParams.get('source_type'), 'lever');
  assert.equal(exported.searchParams.get('search'), 'Terraform');
});

test('reviewing a new job removes it from the new feed and shortlist immediately', () => {
  const { run } = dashboard();
  run(`state.jobs = [{job_id:'one', status:'new', title:'DevOps', score:100}]; state.digest = {items:[{job_id:'one'}]}; elements.onlyNewToggle.checked = true; updateJobInState('one', {status:'saved'});`);
  assert.equal(run('state.filteredJobs.length'), 0);
  assert.equal(run('state.digest.count'), 0);
  assert.equal(run('state.jobs[0].status'), 'saved');
});

test('older network responses cannot replace newer filter results', async () => {
  const { context, run } = dashboard();
  run(`updateSummary = () => {}; updateSourceFilter = () => {}; applyClientFilters = () => {}; updateLoadedStatus = () => {};`);
  const requests = [];
  context.fetch = () => new Promise((resolve) => requests.push(resolve));
  const first = run('fetchJobs()');
  const second = run('fetchJobs()');
  requests[1]({ ok: true, json: async () => ({ items: [{ job_id: 'latest' }] }) });
  await second;
  requests[0]({ ok: true, json: async () => ({ items: [{ job_id: 'obsolete' }] }) });
  await first;
  assert.equal(run('state.jobs[0].job_id'), 'latest');
});

test('one failed insight does not erase successful freshness and source results', async () => {
  const { context, run } = dashboard();
  context.fetch = async (url) => {
    if (url.pathname === '/digest') throw new Error('digest unavailable');
    return { ok: true, json: async () => url.pathname === '/sources' ? { items: [{ source_id: 'one' }] } : { ok: true } };
  };
  await run('fetchInsights()');
  assert.equal(run('state.freshness.ok'), true);
  assert.equal(run('state.sources[0].source_id'), 'one');
  assert.equal(run('state.digest'), null);
});


test('availability filters share a stable cutoff across cursor pages and exports', () => {
  const { run } = dashboard();
  run(`elements.availabilityFilter.value = '7'; state.querySeenAfter = '2026-11-08T18:00:00Z';`);
  const first = new URL(run('buildJobsUrl().toString()'));
  const next = new URL(run("buildJobsUrl('cursor').toString()"));
  const exported = new URL(run('buildExportUrl().toString()'));
  assert.equal(first.searchParams.get('available_only'), 'true');
  for (const url of [next, exported]) assert.equal(url.searchParams.get('seen_after'), first.searchParams.get('seen_after'));
  run(`elements.statusFilter.value = 'saved';`);
  assert.equal(run('seenAfter()'), null);
  assert.equal(new URL(run('buildJobsUrl().toString()')).searchParams.get('available_only'), 'false');
  assert.equal(new URL(run('buildJobsUrl().toString()')).searchParams.get('seen_after'), null);
  assert.equal(new URL(run('buildJobsUrl().toString()')).searchParams.get('eligible_only'), 'false');
  assert.equal(new URL(run('buildJobsUrl().toString()')).searchParams.get('min_score'), null);
  assert.equal(new URL(run('buildJobsUrl().toString()')).searchParams.get('confirmed_us_only'), 'false');
});


test('salary display preserves unknown and open-ended ranges', () => {
  const { run } = dashboard();
  assert.equal(run('formatCompensation(null)'), 'Pay not disclosed');
  assert.equal(run(`formatCompensation({minimum:100000,maximum:140000,currency:'USD'})`), '$100,000–$140,000 / year');
  assert.equal(run(`formatCompensation({minimum:100000,maximum:null,currency:'USD'})`), 'From $100,000 / year');
  assert.equal(run(`formatCompensation({minimum:null,maximum:140000,currency:'USD'})`), 'Up to $140,000 / year');
});

test('empty shortlist explains missing remote eligibility without inventing picks', () => {
  const { run } = dashboard();
  run(`renderDigest = ${readFileSync(resolve(__dirname, '../frontend/app.js'), 'utf8').match(/function renderDigest\(\) \{[\s\S]*?\n\}/)[0]};`);
  run(`state.digest = {count:0,hours:24,items:[],diagnostics:{reason:'no_remote_us',postings_checked:20,sample_limited:false}}; let emptyText; elements.digestJobs.append = (element) => { emptyText = element.textContent; }; renderDigest();`);
  assert.match(run('emptyText'), /20 newly discovered postings checked/);
  assert.match(run('emptyText'), /none had the required remote\/US eligibility/);
});


test('specialization caveats are not presented as positive fit evidence', () => {
  const { run } = dashboard();
  assert.equal(run(`CAUTION_RE.test('specialized model-training role')`), true);
  assert.equal(run(`CAUTION_RE.test('product-development specialization; limited infrastructure ownership evidence')`), true);
  assert.equal(run(`CAUTION_RE.test('responsibilities include production reliability')`), false);
});


test('operational responsibilities lead fit chips without hiding cautions', () => {
  const { run } = dashboard();
  const result = run(`positiveReasons({score_reasons:['remote US confirmed','mentions aws','mentions terraform','salary range below preferred target','responsibilities include production reliability','preferred seniority']}, 3)`);
  assert.deepEqual(Array.from(result), ['responsibilities include production reliability','preferred seniority','remote US confirmed']);
  assert.equal(run(`displayReason('responsibilities include production reliability')`), 'production reliability');
});

function themePage(saved, storageFails = false) {
  const events = {}, attributes = {}, storage = new Map(saved ? [['job-finder-theme', saved]] : []);
  const root = {dataset:{}};
  const button = {textContent:'',setAttribute:(key,value)=>attributes[key]=value,addEventListener:(name,callback)=>events[name]=callback};
  const context = vm.createContext({
    document:{documentElement:root,addEventListener:(name,callback)=>events[name]=callback,querySelector:()=>button},
    localStorage:{getItem:(key)=>{if(storageFails)throw Error('blocked');return storage.get(key)??null;},setItem:(key,value)=>{if(storageFails)throw Error('blocked');storage.set(key,value);}},
  });
  vm.runInContext(readFileSync(resolve(__dirname,'../frontend/theme.js'),'utf8'), context);
  const initialTheme=root.dataset.theme;
  events.DOMContentLoaded();
  return {root,button,attributes,storage,initialTheme,click:()=>events.click()};
}

test('theme defaults dark before rendering and persists a light choice', () => {
  const page = themePage();
  assert.equal(page.initialTheme,'dark');
  assert.equal(page.attributes['aria-label'],'Switch to light theme');
  page.click();
  assert.equal(page.root.dataset.theme,'light');
  assert.equal(page.storage.get('job-finder-theme'),'light');
  assert.equal(page.button.textContent,'Dark mode');
  assert.equal(themePage(page.storage.get('job-finder-theme')).initialTheme,'light');
});

test('invalid or blocked theme storage retains a usable toggle', () => {
  assert.equal(themePage('unexpected').initialTheme,'dark');
  const page = themePage(null,true);
  page.click();
  assert.equal(page.root.dataset.theme,'light');
  page.click();
  assert.equal(page.root.dataset.theme,'dark');
});

test('collection health shows a newer degraded run even while an older run keeps the feed fresh', () => {
  const { run, elements } = dashboard();
  run(`state.freshness = {
    ok: true, max_age_hours: 24, age_seconds: 7200,
    latest_run: {run_id: 'good', health: 'healthy', sources_succeeded: 5, sources_failed: 0, jobs_found: 20, finished_at: new Date().toISOString()},
    latest_attempt: {run_id: 'bad', health: 'degraded', sources_succeeded: 1, sources_failed: 4, jobs_found: 2, finished_at: new Date().toISOString()},
    sources: {tracked: 10, fresh: 6, overdue: 2, failing: 3, overdue_days: 5},
  }; realRenderFreshness();`);
  assert.equal(elements.get('#freshnessStatus').textContent, 'Fresh');
  assert.match(elements.get('#freshnessDetail').textContent, /^Healthy • 5\/5 boards ok • 20 found/);
  assert.equal(elements.get('#freshnessAttempt').hidden, false);
  assert.match(elements.get('#freshnessAttempt').textContent, /Degraded • 1\/5 boards ok • 2 found/);
  assert.equal(elements.get('#freshnessSources').textContent, '6/10 boards fetched in 24h • 2 overdue (5d+) • 3 failing');
});

test('collection health reports what the board search found, from the newest run', () => {
  const { run, elements } = dashboard();
  const line = () => elements.get('#freshnessDiscovery').textContent;
  run(`toggled = null; elements.freshnessDiscovery.classList.toggle = (name, on) => { toggled = on; };
    state.freshness = {ok: true, max_age_hours: 24, age_seconds: 60,
      latest_run: {run_id: 'good', health: 'healthy', finished_at: new Date().toISOString(), discovery: {searches: [{name: 'bing_rss', boards: 9, failed: 0}]}},
      latest_attempt: {run_id: 'bad', health: 'degraded', finished_at: new Date().toISOString(), discovery: {
        searches: [{name: 'hn_hiring', boards: 76, failed: 0}, {name: 'bing_rss', boards: 0, failed: 0}, {name: 'other', boards: 0, failed: 1}],
        checked: 20, added: ['ashby::clickhouse', 'greenhouse::odinlabs'], unreachable: 1, waiting: 38}},
    }; realRenderFreshness();`);
  assert.equal(elements.get('#freshnessDiscovery').hidden, false);
  assert.equal(line(), 'Board search: Hacker News 76 boards • Bing found nothing • other failed • 20 new checked, 2 added (clickhouse, odinlabs), 1 unreachable, 38 waiting');
  assert.equal(run('toggled'), false);

  run(`state.freshness.latest_attempt.discovery = {searches: [{name: 'hn_hiring', boards: 0, failed: 1}, {name: 'bing_rss', boards: 0, failed: 0}]}; realRenderFreshness();`);
  assert.equal(line(), 'Board search: Hacker News failed • Bing found nothing • 0 new checked, 0 added');
  assert.equal(run('toggled'), true);

  run(`state.freshness.latest_attempt.discovery = {}; realRenderFreshness();`);
  assert.equal(elements.get('#freshnessDiscovery').hidden, true);
});

test('collection health hides the attempt warning when the latest run is the successful one', () => {
  const { run, elements } = dashboard();
  run(`state.freshness = {
    ok: true, max_age_hours: 24, age_seconds: 60,
    latest_run: {run_id: 'same', health: 'partial', sources_succeeded: 3, sources_failed: 1, sources_deferred: 2, jobs_found: 9, finished_at: new Date().toISOString()},
    latest_attempt: {run_id: 'same', health: 'partial'},
    sources: {tracked: 0},
  }; realRenderFreshness();`);
  assert.equal(elements.get('#freshnessAttempt').hidden, true);
  assert.equal(elements.get('#freshnessSources').hidden, true);
  assert.match(elements.get('#freshnessDetail').textContent, /^Partial • 3\/4 boards ok, 2 deferred • 9 found/);
});

test('collection health with no successful run still reports the failed attempt', () => {
  const { run, elements } = dashboard();
  run(`state.freshness = {ok: false, max_age_hours: 24, latest_run: null, error: 'No successful crawl runs found',
    latest_attempt: {run_id: 'x', health: 'failed', sources_succeeded: 0, sources_failed: 3, jobs_found: 0, finished_at: new Date().toISOString()}}; realRenderFreshness();`);
  assert.equal(elements.get('#freshnessStatus').textContent, 'Unavailable');
  assert.equal(elements.get('#freshnessLastRun').textContent, 'No successful crawl');
  assert.match(elements.get('#freshnessAttempt').textContent, /Failed • 0\/3 boards ok/);
});

test('local mode calls the API without credentials', async () => {
  const { context, run } = dashboard();
  const calls = [];
  context.fetch = async (url, options) => { calls.push(options); return { ok: true, status: 200, json: async () => ({ item: {} }) }; };
  await run(`updateJob('one', {status: 'saved'})`);
  assert.deepEqual(Object.keys(calls[0].headers), ['Content-Type']);
});

test('signed-out visitors see the sign-in panel and no data is requested', async () => {
  const { context, elements, run } = dashboard();
  elements.get('#signInButton').addEventListener = elements.get('#signOutButton').addEventListener = () => {};
  elements.get('#signInPanel').hidden = true;
  context.fetch = () => assert.fail('no request expected');
  context.createAuth = () => ({ completeSignIn: async () => { throw new Error('Please try again.'); }, signedIn: () => false });
  assert.equal(await run('startSession({})'), false);
  assert.equal(elements.get('#top').hidden, true);
  assert.equal(elements.get('#signInPanel').hidden, false);
  assert.equal(elements.get('#signInMessage').textContent, 'Please try again.');
});

test('every API call goes through the signed-in session once there is one', async () => {
  const { context, run } = dashboard();
  const paths = [];
  context.fetch = () => assert.fail('request skipped sign-in');
  context.record = async (url) => { paths.push(new URL(url).pathname); return { ok: false, status: 500, json: async () => ({}) }; };
  run('state.auth = { fetch: record }');
  await Promise.allSettled([run('fetchJobs()'), run('fetchInsights()'), run(`updateJob('a', {})`), run(`updateSource('b', {})`), run('exportJobs()'), run(`loadJobDetail('c')`), run('followSource({ preventDefault() {} })')]);
  assert.deepEqual(paths.sort(), ['/digest', '/health/freshness', '/jobs', '/jobs/a', '/jobs/c', '/jobs/export', '/sources', '/sources', '/sources/b']);
});

test('rate-limited requests explain what to do', async () => {
  const { context, run } = dashboard();
  context.fetch = async () => ({ ok: false, status: 429 });
  await assert.rejects(run('fetchJobs()'), /Too many requests/);
});
