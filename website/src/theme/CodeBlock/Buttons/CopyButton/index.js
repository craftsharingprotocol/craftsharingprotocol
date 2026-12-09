import React from 'react';
import CopyButton from '@theme-original/CodeBlock/Buttons/CopyButton';
import {CodeBlockContextProvider, useCodeBlockContext} from '@docusaurus/theme-common/internal';
import {hasPrompts, stripPrompts} from '../../prompt.mjs';

export default function CopyButtonWrapper(props) {
  const context = useCodeBlockContext();
  if (!hasPrompts(context.metadata.language)) {
    return <CopyButton {...props} />;
  }
  const metadata = {...context.metadata, code: stripPrompts(context.metadata.code)};
  return (
    <CodeBlockContextProvider metadata={metadata} wordWrap={context.wordWrap}>
      <CopyButton {...props} />
    </CodeBlockContextProvider>
  );
}
