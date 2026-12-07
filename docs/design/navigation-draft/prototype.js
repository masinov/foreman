// Joins the drawings of the navigation draft into something to click through.
// It changes no drawing: it loads each one, and answers clicks.
(() => {
  const DOWN = 'M1 2.5l3 3 3-3', RIGHT = 'M2.5 1l3 3-3 3';
  // The pairs drawn with and without the path line are one page here: the switch decides.
  const SAME = { '02-project-without-path.html': '01-project-with-path.html', '05-task-without-path.html': '04-task-with-path.html', '03-phone-drawer.html': '01-project-with-path.html' };
  const START = '01-project-with-path.html';
  let showPath = true, sideOn = true, toastTimer = null;

  const toast = (text) => {
    document.querySelector('.proto-toast')?.remove();
    const el = Object.assign(document.createElement('div'), { className: 'proto-toast', textContent: text });
    el.setAttribute('role', 'status');
    document.body.appendChild(el);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.remove(), 2600);
  };
  const apply = () => {
    document.body.classList.toggle('proto-no-path', !showPath);
    document.body.classList.toggle('proto-side-off', !sideOn);
  };
  const closeMenus = () => document.querySelectorAll('.proto-menu').forEach((m) => m.remove());
  const label = (node) => [node.querySelector('.key')?.textContent, node.querySelector('.label')?.textContent].filter(Boolean).join(' ');

  async function load(page, push = true) {
    page = SAME[page] || page;
    const response = await fetch(page);
    if (!response.ok) { toast(`${page} could not be loaded`); return; }
    const drawn = new DOMParser().parseFromString(await response.text(), 'text/html');
    document.querySelector('.app')?.remove();
    closeMenus();
    document.body.classList.remove('drawer-open');
    document.body.appendChild(document.importNode(drawn.querySelector('.app'), true));
    document.title = drawn.title;
    if (push) history.pushState({ page }, '', '#' + page);
    wire();
    apply();
    window.scrollTo(0, 0);
  }

  // The path of a node of the tree: its group, or the project's name, then every node above it.
  function pathOf(node) {
    const steps = [];
    for (let li = node.closest('li'); li; li = li.parentElement.closest('li')) steps.unshift(li.querySelector(':scope > a.node'));
    const tree = node.closest('ul.tree');
    const switcher = tree.previousElementSibling?.classList.contains('switcher') ? tree.previousElementSibling : null;
    const root = switcher ? switcher.firstChild.textContent.trim() : 'Workspace';
    return { root, steps };
  }

  // A view the draft does not draw: its place in the tree and its path are still shown.
  function notDrawn(node) {
    const { root, steps } = pathOf(node);
    document.querySelectorAll('.nav [aria-current]').forEach((n) => n.removeAttribute('aria-current'));
    node.setAttribute('aria-current', 'page');
    const main = document.querySelector('main.page');
    const crumbs = [root, ...steps.slice(0, -1).map(label)].map((t) => `<a href="#">${t}</a><span aria-hidden="true">/</span>`).join('');
    main.innerHTML = `<div class="titlerow"><div class="t"><nav class="path" aria-label="Where you are">${crumbs}<span class="here" aria-current="page">${label(node)}</span></nav><h1>${label(node)}</h1></div></div><p class="proto-empty">This view is not drawn in the draft. The tree on the left and the path above show where it would be; the README lists what it would hold.</p>`;
    main.querySelectorAll('a').forEach((a) => a.addEventListener('click', (e) => e.preventDefault()));
    document.body.classList.remove('drawer-open');
    const side = document.querySelector('.side-head .note:last-child');
    if (side) side.textContent = 'You are on: ' + label(node);
  }

  function toggle(node) {
    const open = node.getAttribute('aria-expanded') !== 'true';
    let children = node.nextElementSibling;
    if (!children && open) {
      children = document.createElement('ul');
      const depth = Number(node.style.getPropertyValue('--depth') || 0) + 1;
      children.innerHTML = `<li><a class="node more" href="#" style="--depth:${depth}"><span class="chev"></span><span class="label">Its tasks are not drawn</span></a></li>`;
      node.after(children);
      children.querySelector('a').addEventListener('click', (e) => e.preventDefault());
    }
    if (children) children.hidden = !open;
    node.setAttribute('aria-expanded', String(open));
    node.querySelector('.chev path')?.setAttribute('d', open ? DOWN : RIGHT);
  }

  function switcherMenu(button) {
    if (document.querySelector('.proto-menu')) { closeMenus(); return; }
    const menu = document.createElement('div');
    menu.className = 'proto-menu';
    menu.setAttribute('role', 'menu');
    const box = button.getBoundingClientRect();
    Object.assign(menu.style, { left: box.left + 'px', top: box.bottom + 4 + window.scrollY + 'px', position: 'fixed' });
    for (const [name, note] of [['Foreman', 'this project'], ['Second project', ''], ['Third project', ''], ['All projects', 'the workspace']]) {
      const item = document.createElement('button');
      item.type = 'button';
      item.setAttribute('role', 'menuitem');
      item.innerHTML = `<span>${name}</span><span class="quiet" style="margin-left:auto">${note}</span>`;
      item.addEventListener('click', () => { closeMenus(); toast(name === 'Foreman' ? 'You are in Foreman.' : `Only the Foreman project is drawn: its tree would be replaced by ${name}'s.`); });
      menu.appendChild(item);
    }
    document.body.appendChild(menu);
  }

  function wire() {
    for (const a of document.querySelectorAll('.app a[href]')) {
      a.addEventListener('click', (event) => {
        const href = a.getAttribute('href');
        const inTree = a.classList.contains('node') && a.closest('.nav');
        if (inTree && event.target.closest('.chev') && a.hasAttribute('aria-expanded')) { event.preventDefault(); toggle(a); return; }
        if (/\.html$/.test(href)) { event.preventDefault(); load(href); return; }
        if (href === '#') {
          event.preventDefault();
          if (inTree && a.hasAttribute('aria-expanded') && !a.hasAttribute('aria-current')) toggle(a);
          if (inTree && !a.classList.contains('more')) notDrawn(a); else if (!inTree) toast('Not drawn in this draft.');
        }
      });
    }
    document.querySelector('.strip button[aria-label="Open the menu"]')?.addEventListener('click', (e) => {
      const open = document.body.classList.toggle('drawer-open');
      e.currentTarget.setAttribute('aria-expanded', String(open));
    });
    document.querySelector('.scrim')?.addEventListener('click', () => document.body.classList.remove('drawer-open'));
    const closeDrawer = document.querySelector('.nav-head button');
    closeDrawer?.addEventListener('click', () => document.body.classList.remove('drawer-open'));
    document.querySelector('.switcher')?.addEventListener('click', (e) => { e.stopPropagation(); switcherMenu(e.currentTarget); });
    const sideButton = document.querySelector('.strip .right button[aria-pressed]');
    if (sideButton) {
      sideButton.setAttribute('aria-pressed', String(sideOn));
      sideButton.classList.toggle('on', sideOn);
      sideButton.addEventListener('click', () => { sideOn = !sideOn; sideButton.setAttribute('aria-pressed', String(sideOn)); sideButton.classList.toggle('on', sideOn); apply(); });
    }
    for (const b of document.querySelectorAll('.app button:not(.switcher)')) {
      if (b === sideButton || b === closeDrawer || b.getAttribute('aria-label') === 'Open the menu') continue;
      b.addEventListener('click', () => toast('This button does nothing in the draft.'));
    }
  }

  document.addEventListener('click', (e) => { if (!e.target.closest('.proto-menu')) closeMenus(); });
  window.addEventListener('popstate', (e) => load(e.state?.page || location.hash.slice(1) || START, false));
  window.addEventListener('message', (e) => { if (e.data?.foremanDraft) { showPath = e.data.path; apply(); } });
  load(location.hash.slice(1) || START, false);
})();
