export function monitorChanges({ current, read, update, failed }) {
  let pending = false;
  return async function check() {
    const before = current();
    if (!before || pending) return;
    pending = true;
    try {
      const after = before.last_change;
      let changes;
      try {
        changes = await read('changes?after=' + after);
      } catch (error) {
        if (error.code !== 'history_removed') throw error;
      }
      if (before !== current()) return;
      const next = changes?.length === 0 ? null : await read('timeline', changes);
      if (before === current()) update(next, after);
    } catch (error) {
      if (before === current()) failed(error);
    } finally {
      pending = false;
    }
  };
}
