const {specRoute, snapshotRoot, snapshotPath} = require('./versions');

function artifactPath(href) {
  const path = href.replace(/^(?:\.\.\/)?spec\//, '');
  return /^(?:schemas\/[\w-]+\.schema\.json|openrpc\.json)(?:#.*)?$/.test(path) ? path : null;
}

module.exports = function specSchemaLinks() {
  return (root, file) => {
    const filename = file?.path?.replaceAll('\\', '/') || '';
    const offset = filename.lastIndexOf('/' + snapshotRoot + '/');
    const snapshot = offset === -1 ? null : snapshotPath(filename.slice(offset + 1));
    const prefix = specRoute(snapshot?.view || 'current');

    function visit(node) {
      if (node.type === 'link' || node.type === 'definition') {
        const path = artifactPath(node.url);
        // Hashed JSON assets break file-relative schema references.
        if (path) node.url = `pathname://${prefix}/${path}`;
      }
      if (node.type === 'html') {
        node.value = node.value.replace(/href="([^"]+)"/g, (original, href) => {
          const path = artifactPath(href);
          return path ? `href="${prefix}/${path}"` : original;
        });
      }
      if ((node.type === 'mdxJsxFlowElement' || node.type === 'mdxJsxTextElement') && node.name === 'a') {
        for (const attribute of node.attributes) {
          if (attribute.name !== 'href' || typeof attribute.value !== 'string') continue;
          const path = artifactPath(attribute.value);
          if (path) attribute.value = `${prefix}/${path}`;
        }
      }
      for (const child of node.children || []) visit(child);
    }
    visit(root);
  };
};
