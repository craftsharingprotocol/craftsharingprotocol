import React from 'react';
import Container from '@theme/CodeBlock/Container';
import styles from './CommandExample.module.css';

export default function CommandExample({title, inputLabel, outputLabel, output, children}) {
  return (
    <Container as="div" role="group" aria-label={title} className={styles.example}>
      <div className={styles.title}>{title}</div>
      <div className={styles.input}>
        <div className={styles.label}>{inputLabel}</div>
        {children}
      </div>
      <div className={styles.result}>
        <div className={styles.label}>{outputLabel}</div>
        <pre className={styles.output}><code>{output}</code></pre>
      </div>
    </Container>
  );
}
