const examples = new Map([
  ['sh', {title: 'Terminal', inputLabel: 'Command', outputLanguage: 'text', outputLabels: ['Expected output', 'Sample output']}],
  ['user', {title: 'AI agent', inputLabel: 'You', outputLanguage: 'agent', outputLabels: ['Sample response']}],
]);

function fenceTitle(node) {
  return /^title="([^"]+)"$/.exec(node.meta ?? '')?.[1];
}

module.exports = function commandExamples() {
  return (root) => {
    for (let index = 0; index < root.children.length - 1; index++) {
      const input = root.children[index];
      const output = root.children[index + 1];
      if (input.type !== 'code' || output.type !== 'code') continue;

      const example = examples.get(input.lang);
      const outputLabel = fenceTitle(output);
      if (!example || fenceTitle(input) !== example.title || output.lang !== example.outputLanguage ||
          !example.outputLabels.includes(outputLabel)) continue;

      const props = {title: example.title, inputLabel: example.inputLabel, outputLabel, output: output.value};
      root.children.splice(index, 2, {
        type: 'mdxJsxFlowElement',
        name: 'CommandExample',
        attributes: Object.entries(props).map(([name, value]) => ({type: 'mdxJsxAttribute', name, value})),
        children: [{...input, meta: null}],
      });
    }
  };
};
