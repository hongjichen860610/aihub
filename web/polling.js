// Serialize refreshes. Explicit requests during a probe get one fresh pass afterwards.
function makeRefresh(collect, delay) {
  let timer, active, pending = false;
  function schedule() {
    clearTimeout(timer);
    if (!document.hidden) timer = setTimeout(refresh, delay());
  }
  function refresh() {
    clearTimeout(timer);
    if (active) {
      pending = true;
      return active;
    }
    active = Promise.resolve().then(async () => {
      do {
        pending = false;
        await collect();
      } while (pending && !document.hidden);
    }).finally(() => {
      active = null;
      schedule();
    });
    return active;
  }
  document.addEventListener("visibilitychange", () => {
    clearTimeout(timer);
    if (!document.hidden) refresh();
  });
  return refresh;
}
