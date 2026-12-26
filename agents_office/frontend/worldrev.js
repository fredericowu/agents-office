// An old tab meets a snapshot version it does not know: reload, but only once per session so a stale cache cannot loop.
// `getStorage` is called only once the version is newer, inside the guard: a browser that blocks storage must not stop a render.
// (The structure itself is fetched and drawn by worldsync.js, which also holds the snapshot that needs it.)
export function shouldReloadFor(version, mine, getStorage) {
  if (!(version > mine)) return false;
  try {
    const storage = getStorage();
    const k = 'office.snapshot.reloaded';
    if (storage.getItem(k) === String(version)) return false;
    storage.setItem(k, String(version));
  } catch (e) { /* no storage: reload once is better than never */ }
  return true;
}
