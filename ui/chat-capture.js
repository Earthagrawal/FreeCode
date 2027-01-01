(expectedUrl, final = false) => {
  if (location.href !== expectedUrl) return null;
  const key = Symbol.for('unigravity.chat');
  let state = window[key];
  if (state && (state.url !== expectedUrl || final)) {
    state.observer.disconnect();
    delete window[key];
    state = null;
  }
  if (!final) {
    if (!state) {
      state = window[key] = {url: expectedUrl, dirty: true};
      state.observer = new MutationObserver(() => {
        if (location.href !== state.url) {
          state.observer.disconnect();
          if (window[key] === state) delete window[key];
        } else {
          state.dirty = true;
        }
      });
      state.observer.observe(document, {subtree: true, childList: true, characterData: true,
        attributes: true, attributeFilter: ['data-message-author-role', 'data-testid', 'hidden']});
    }
    if (!state.dirty) return null;
    state.dirty = false;
  }

  const roles = ['[data-message-author-role="user"]', '[data-message-author-role="assistant"]'];
  let selectors;
  switch (location.origin) {
    case 'https://gemini.google.com': selectors = ['user-query', 'model-response']; break;
    case 'https://claude.ai': selectors = ['[data-testid="user-message"]', '.font-claude-response']; break;
    case 'https://chatgpt.com': selectors = roles; break;
    default: return null;
  }
  let nodes = document.querySelectorAll(selectors.join(','));
  if (!nodes.length) {
    selectors = roles;
    nodes = document.querySelectorAll(roles.map(s => 'main ' + s).join(','));
  }
  const turns = [];
  for (const node of nodes) {
    if (!node.getClientRects().length || node.closest('nav,aside,[contenteditable="true"]')) continue;
    const user = node.matches(selectors[0]);
    let body = node;
    if (node.matches('user-query')) body = node.querySelector('.query-text') || node.querySelector('user-query-content');
    if (node.matches('model-response')) {
      const answers = node.querySelectorAll('message-content');
      if (answers.length !== 1) return null;
      body = answers[0];
    }
    if (!body) return null;
    const text = body.innerText.trim();
    const last = turns.at(-1);
    if (user) {
      if (!text || (last && !last.assistant)) return null;
      turns.push({user: text, assistant: ''});
    } else {
      if (!last || last.assistant) return null;
      last.assistant = text;
    }
  }
  return turns.length ? turns : null;
}
