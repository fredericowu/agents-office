// The two gates in front of the tower, in order: 1. workspace login, 2. an Office role that can see a building.
// The server decides both; this module only reads its answer, so nothing is drawn and no structure or model is asked
// for until the answer is "ok". Pure: the fetch function is passed in.

export const GATES = {
  login: { pill: 'SIGN IN', title: 'SIGN IN REQUIRED', text: 'Sign in to this workspace to see the office.' },
  removed: { pill: 'REMOVED', title: 'REMOVED', text: 'An administrator removed you from this office for a while. This page returns by itself when that ends.' },
  'no-access': { pill: 'NO ACCESS', title: 'NO ACCESS', text: 'This key or account has no role that can see a building of this office. Ask a workspace owner or admin to give it a role.' },
};

// 'ok' | 'login' | 'no-access' | 'removed'. Anything unclear is 'ok': the normal load path then shows its own failure.
// `cid` is this tab's client id: a kicked key has no account, the kick matches its tab only.
export async function probe(fetchFn, cid = '') {
  let r;
  try { r = await fetchFn(cid ? 'api/status?cid=' + encodeURIComponent(cid) : 'api/status', { cache: 'no-store', credentials: 'same-origin' }); } catch (e) { return 'ok'; }
  if (r.status === 403) {   // 403 `removed` is a kick, any other 403 is a missing sign-in
    try { const d = await r.json(); if (d && d.detail === 'removed') return 'removed'; } catch (e) { /* not our JSON */ }
    return 'login';
  }
  if (r.status === 401) return 'login';
  if (!r.ok) return 'ok';
  let d;
  try { d = await r.json(); } catch (e) { return 'login'; }   // a 200 that is not our JSON is a sign-in page
  return d && d.hub && d.hub.access === 'none' ? 'no-access' : 'ok';
}
