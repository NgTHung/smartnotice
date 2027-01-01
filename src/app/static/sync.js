export function monitorChanges({ current, read, update, failed }) {
  let pending = false;
  return async function check() {
    const before = current();
    if (!before || pending) return;
    pending = true;
    try {
      const after = before.last_change;
      let refresh;
      try {
        refresh = (await read('changes?after=' + after)).length > 0;
      } catch (error) {
        if (error.code !== 'history_removed') throw error;
        refresh = true;
      }
      if (before !== current()) return;
      const next = refresh ? await read('timeline') : null;
      if (before === current()) update(next, after);
    } catch (error) {
      if (before === current()) failed(error);
    } finally {
      pending = false;
    }
  };
}
