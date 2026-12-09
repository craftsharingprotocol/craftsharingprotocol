import React, {useId} from 'react';
import {useStorageSlot} from '@docusaurus/theme-common';
import DocItemTOCDesktop from '@theme-original/DocItem/TOC/Desktop';
import PageOutlineIcon from '@site/src/components/PageOutlineIcon';
import styles from './styles.module.css';

export default function DesktopPageOutline() {
  const [preference, storage] = useStorageSlot('csp.docs.desktop-outline');
  const expanded = preference !== 'collapsed';
  const headingId = useId();

  function rememberPreference(event) {
    const {open} = event.currentTarget;
    if (open === expanded) return;
    if (open) storage.del();
    else storage.set('collapsed');
  }

  return (
    <details className={styles.outline} open={expanded} onToggle={rememberPreference}>
      <summary className={styles.toggle} aria-label="On this page" title={expanded ? 'Hide page outline' : 'On this page'}>
        <PageOutlineIcon />
      </summary>
      <nav aria-labelledby={headingId}>
        <p id={headingId} className={styles.heading}>On this page</p>
        <DocItemTOCDesktop />
      </nav>
    </details>
  );
}
