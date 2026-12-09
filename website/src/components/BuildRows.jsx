import React from 'react';
import Link from '@docusaurus/Link';
import useBaseUrl from '@docusaurus/useBaseUrl';
import styles from './BuildRows.module.css';

function RowIcon({ path }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d={path} />
    </svg>
  );
}

function Row({ title, iconPath, children }) {
  return (
    <article className={styles.row}>
      <h3>
        <RowIcon path={iconPath} />
        {title}
      </h3>
      <div className={styles.body}>{children}</div>
    </article>
  );
}

export default function BuildRows() {
  const screenshot = useBaseUrl('/csp-inspector.webp');
  return (
    <div className={styles.rows}>
      <Row title="Read" iconPath="M12 6a8 8 0 0 0-9-1v14a8 8 0 0 1 9 1 8 8 0 0 1 9-1V5a8 8 0 0 0-9 1Zm0 0v14">
        <p>
          The <Link to="/specification">specification</Link>, its{' '}
          <Link to="/specification/openrpc">OpenRPC reference</Link>, and{' '}
          <Link to="/specification/json-schemas">JSON Schemas</Link> for every file.
        </p>
      </Row>
      <Row title="Try" iconPath="M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z M10 8.5 15 12l-5 3.5v-7Z">
        <p>
          Use the <Link to="/developer-tools/inspector">CSP Inspector</Link> to explore stores and try backend
          requests in your browser. <Link to="/developer-tools/inspector#start">Start it</Link>, then send{' '}
          <code>crafts/fetch</code>.
        </p>
        <img
          className={styles.screenshot}
          src={screenshot}
          alt="CSP Inspector sending a crafts/search request and showing the JSON-RPC response."
          loading="lazy"
        />
      </Row>
      <Row title="Build" iconPath="m12 3 8 4.5-8 4.5-8-4.5L12 3Zm-8 9 8 4.5 8-4.5m-16 4.5 8 4.5 8-4.5">
        <p>
          The <Link to="/developer-tools/sdk">Python SDK</Link> helps you build CSP clients and backends in Python
          and verifies crafts. The <Link to="/implementations/backends/file">file</Link> and{' '}
          <Link to="/implementations/backends/github">GitHub</Link> backends are working examples. Test writes against a disposable store with the{' '}
          <Link to="/developer-tools/conformance">backend conformance runner</Link>.
        </p>
      </Row>
      <Row title="Integrate" iconPath="M9 3v5m6-5v5M7 8h10v3a5 5 0 0 1-10 0V8Zm5 8v5">
        <p>
          Add CSP to your own tools and workflows.{' '}
          <Link to="/implementations/agent-kit">CSP Agent Kit</Link> is a working example.
        </p>
      </Row>
    </div>
  );
}
