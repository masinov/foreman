/**
 * Make the window `width` wide for what the app asks of `matchMedia`, which
 * jsdom does not have. Returns `resize(width)`; `vi.unstubAllGlobals()` puts
 * it back.
 */
export function stubWidth(width) {
  let current = width;
  const lists = new Set();
  const holds = (query) => current <= Number(/max-width: (\d+)px/.exec(query)[1]);
  vi.stubGlobal("matchMedia", (query) => {
    const listeners = new Set();
    const list = {
      get matches() {
        return holds(query);
      },
      addEventListener: (_type, listener) => listeners.add(listener),
      removeEventListener: (_type, listener) => listeners.delete(listener),
      listeners,
    };
    lists.add(list);
    return list;
  });
  return (next) => {
    current = next;
    for (const list of lists) for (const listener of [...list.listeners]) listener();
  };
}
