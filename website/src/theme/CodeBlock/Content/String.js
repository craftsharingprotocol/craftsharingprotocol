import React, {useEffect, useRef} from 'react';
import {useThemeConfig} from '@docusaurus/theme-common';
import {
  CodeBlockContextProvider,
  createCodeBlockMetadata,
  useCodeWordWrap,
} from '@docusaurus/theme-common/internal';
import CodeBlockLayout from '@theme/CodeBlock/Layout';
import {addPrompts} from '../prompt.mjs';

function useCodeBlockMetadata(props) {
  const {prism} = useThemeConfig();
  const metadata = createCodeBlockMetadata({
    code: props.children,
    className: props.className,
    metastring: props.metastring,
    magicComments: prism.magicComments,
    defaultLanguage: prism.defaultLanguage,
    language: props.language,
    title: props.title,
    showLineNumbers: props.showLineNumbers,
  });
  return {...metadata, code: addPrompts(metadata.code, metadata.language)};
}

// ```text fences hold prose/data dumps, not commands meant for copy-paste, so
// default them to wrapped instead of horizontally scrolling. Still routed
// through Docusaurus's real wordWrap toggle (not a CSS override) so the
// built-in button stays available to switch back to unwrapped.
export default function CodeBlockString(props) {
  const metadata = useCodeBlockMetadata(props);
  const wordWrap = useCodeWordWrap();
  const hasAutoWrapped = useRef(false);

  useEffect(() => {
    if (metadata.language === 'text' && !hasAutoWrapped.current) {
      hasAutoWrapped.current = true;
      wordWrap.toggle();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [metadata.language]);

  return (
    <CodeBlockContextProvider metadata={metadata} wordWrap={wordWrap}>
      <CodeBlockLayout />
    </CodeBlockContextProvider>
  );
}
