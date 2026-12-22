/* Render ```mermaid fenced blocks (mkdocs emits <pre><code class="language-mermaid">)
 * using mermaid.js from jsDelivr (loaded via extra_javascript in mkdocs.yml). */
document.addEventListener('DOMContentLoaded', function () {
  if (typeof mermaid === 'undefined') {
    return;
  }
  document.querySelectorAll('pre > code.language-mermaid').forEach(function (code) {
    var div = document.createElement('div');
    div.className = 'mermaid';
    div.textContent = code.textContent;
    code.parentElement.replaceWith(div);
  });
  mermaid.initialize({ startOnLoad: false, securityLevel: 'strict' });
  mermaid.run();
});
