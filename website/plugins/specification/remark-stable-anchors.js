module.exports = function stableAnchors() {
  return (root) => {
    for (let index = 0; index < root.children.length - 1; index++) {
      const anchor = root.children[index];
      const heading = root.children[index + 1];
      if (heading.type !== 'heading') continue;
      let value;
      if (anchor.type === 'html') value = anchor.value;
      if (anchor.type === 'paragraph' && anchor.children.every(child => child.type === 'html')) {
        value = anchor.children.map(child => child.value).join('');
      }
      if (anchor.type === 'mdxJsxFlowElement' && anchor.name === 'a' && anchor.children.length === 0 &&
          anchor.attributes.length === 1 && anchor.attributes[0].name === 'id' &&
          typeof anchor.attributes[0].value === 'string') {
        value = `<a id="${anchor.attributes[0].value}"></a>`;
      }
      const match = /^<a id="([a-z][\w-]*)"><\/a>$/.exec(value?.trim() ?? '');
      if (!match) continue;
      heading.data ??= {};
      heading.data.hProperties ??= {};
      heading.data.hProperties.id = match[1];
      root.children.splice(index, 1);
      index--;
    }
  };
};
