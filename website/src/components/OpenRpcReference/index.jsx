import React, {useEffect} from 'react';
import Heading from '@theme/Heading';
import CodeBlock from '@theme/CodeBlock';
import Markdown, {defaultUrlTransform} from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {constraints, isSharedType, methodGroups, methodId, resolve, schemaFields, typeId, typeInfo} from './model.mjs';
import styles from './styles.module.css';

function Description({children}) {
  // Imported OpenRPC schemas link to sections of the OpenRPC specification.
  return <Markdown remarkPlugins={[remarkGfm]}
    urlTransform={url => defaultUrlTransform(url.startsWith('#') ? `https://spec.open-rpc.org/${url}` : url)}>
    {children}
  </Markdown>;
}

function Type({document, schema}) {
  const {label, reference} = typeInfo(document, schema);
  return reference ? <a href={`#${typeId(reference)}`}><code>{label}</code></a> : <code>{label}</code>;
}

function Fields({document, fields}) {
  return <div className={styles.table}>
    <table className={styles.fields}>
      <thead><tr><th>Field</th><th>Description</th><th>Required</th><th>Type</th><th>Constraints</th></tr></thead>
      <tbody>{fields.map(field => <tr key={field.name}>
        <td><code>{field.name}</code></td>
        <td><Description>{field.description || resolve(document, field.schema)?.description}</Description></td>
        <td>{field.required ? 'yes' : 'no'}</td>
        <td><Type document={document} schema={field.schema} /></td>
        <td>{constraints(document, field.schema)}</td>
      </tr>)}</tbody>
    </table>
  </div>;
}

function Schema({document, schema}) {
  const resolved = resolve(document, schema);
  const fields = schemaFields(document, schema);
  const items = resolved?.type === 'array' ? schemaFields(document, resolved.items) : [];
  return <>
    <p><Type document={document} schema={schema} /></p>
    {resolved?.description && <Description>{resolved.description}</Description>}
    {fields.length > 0 && <Fields document={document} fields={fields} />}
    {items.length > 0 && <><p>Each array item has these fields:</p><Fields document={document} fields={items} /></>}
    <details>
      <summary>JSON Schema</summary>
      <CodeBlock language="json">{JSON.stringify(resolved, null, 2)}</CodeBlock>
    </details>
  </>;
}

export default function OpenRpcReference({document}) {
  useEffect(() => {
    const revealType = () => {
      const target = window.document.getElementById(window.location.hash.slice(1));
      if (target?.tagName === 'DETAILS') target.open = true;
    };
    revealType();
    window.addEventListener('hashchange', revealType);
    return () => window.removeEventListener('hashchange', revealType);
  }, []);
  return <div className={styles.reference}>
    <p>Contract version: <code>{document.info.version}</code>.</p>
    <Description>{document.info.description}</Description>
    {methodGroups(document).map(group => <section key={group.name}>
      <Heading as="h2" id={group.name}>{group.label}</Heading>
      {group.methods.map(method => <section key={method.name} className={styles.method}>
        <Heading as="h3" id={methodId(method.name)}><code>{method.name}</code></Heading>
        {method.deprecated && <p><strong>Deprecated</strong></p>}
        {method.summary && <Description>{method.summary}</Description>}
        {method.description && <Description>{method.description}</Description>}
        <h4>Parameters</h4>
        {method.params.length ? <Fields document={document} fields={method.params} /> : <p>No parameters.</p>}
        <h4>Result</h4>
        <Schema document={document} schema={method.result.schema} />
        <h4>Errors</h4>
        {method.errors?.length ? <div className={styles.table}><table>
          <thead><tr><th>Code</th><th>Name</th><th>Meaning</th></tr></thead>
          <tbody>{method.errors.map(value => {
            const error = resolve(document, value);
            const name = value.$ref?.split('/').at(-1) || error.message;
            return <tr key={error.code}><td><code>{error.code}</code></td><td><code>{name}</code></td>
              <td><Description>{document['x-csp-errors']?.[name]?.description || error.message}</Description></td></tr>;
          })}</tbody>
        </table></div> : <p>No application errors are declared.</p>}
      </section>)}
    </section>)}
    <Heading as="h2" id="shared-types">Shared types</Heading>
    {Object.entries(document.components.schemas).filter(([name]) => isSharedType(name)).map(([name, schema]) =>
      <details key={name} id={typeId(name)} className={styles.sharedType}>
        <summary><code>{name}</code></summary>
        <Schema document={document} schema={schema} />
      </details>)}
  </div>;
}
