// A change describes one transition. Refresh the full board to get current evidence,
// merged events, and the matching profile in a single server snapshot.
export function monitorChanges({ current, read, update, failed }) {
  let pending = false;
  return async function check() {
    const before = current();
    if (!before || pending) return;
    pending = true;
    try {
      const after = before.changes.at(-1)?.seq ?? 0;
      const changes = await read('changes?after=' + after);
      if (before !== current()) return;
      const next = changes.length ? await read('timeline') : null;
      if (before === current()) update(next, after);
    } catch (error) {
      if (before === current()) failed(error);
    } finally {
      pending = false;
    }
  };
}
