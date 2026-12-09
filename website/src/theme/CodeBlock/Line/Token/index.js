import React from 'react';
import {useCodeBlockContext} from '@docusaurus/theme-common/internal';
import {hasPrompts, promptLength} from '../../prompt.mjs';

// Prompts ("$ " or "❯ ") are shown but excluded from text selection.
export default function CodeBlockLineToken({line, token, children, ...props}) {
  const {metadata} = useCodeBlockContext();
  const index = line.indexOf(token);
  if (!hasPrompts(metadata.language) || index < 0 || typeof children !== 'string') {
    return <span {...props}>{children}</span>;
  }
  const lineText = line.map((t) => t.content).join('');
  const start = line.slice(0, index).reduce((sum, t) => sum + t.content.length, 0);
  const prompt = Math.min(Math.max(promptLength(lineText) - start, 0), children.length);
  if (prompt === 0) {
    return <span {...props}>{children}</span>;
  }
  return (
    <span {...props}>
      <span className="code-prompt">{children.slice(0, prompt)}</span>
      {children.slice(prompt)}
    </span>
  );
}
