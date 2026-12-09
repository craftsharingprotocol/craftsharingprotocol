import React, {useEffect, useId, useRef, useState} from 'react';
import {useDoc} from '@docusaurus/plugin-content-docs/client';
import TOCItems from '@theme/TOCItems';
import PageOutlineIcon from '@site/src/components/PageOutlineIcon';
import styles from './styles.module.css';

export default function MobilePageOutline() {
  const {toc, frontMatter} = useDoc();
  const [expanded, setExpanded] = useState(false);
  const panelId = useId();
  const headingId = `${panelId}-heading`;
  const button = useRef(null);
  const outline = useRef(null);

  useEffect(() => {
    if (!expanded) return;
    function dismissOutside(event) {
      if (!outline.current.contains(event.target)) setExpanded(false);
    }
    document.addEventListener('pointerdown', dismissOutside);
    document.addEventListener('focusin', dismissOutside);
    return () => {
      document.removeEventListener('pointerdown', dismissOutside);
      document.removeEventListener('focusin', dismissOutside);
    };
  }, [expanded]);

  function onKeyDown(event) {
    if (expanded && event.key === 'Escape') {
      event.preventDefault();
      setExpanded(false);
      button.current.focus();
    }
  }

  return (
    <div ref={outline} className={`theme-doc-toc-mobile ${styles.outline}`} onKeyDown={onKeyDown}>
      <button
        ref={button}
        type="button"
        className={`clean-btn ${styles.toggle}`}
        aria-expanded={expanded}
        aria-controls={panelId}
        aria-label="On this page"
        title="On this page"
        onClick={() => setExpanded(!expanded)}>
        <PageOutlineIcon />
      </button>
      <nav
        id={panelId}
        className={styles.headings}
        aria-labelledby={headingId}
        hidden={!expanded}
        onClick={event => {
          if (event.target.closest('a')) setExpanded(false);
        }}>
        <p id={headingId} className={styles.heading}>On this page</p>
        {expanded && (
          <TOCItems
            toc={toc}
            minHeadingLevel={frontMatter.toc_min_heading_level}
            maxHeadingLevel={frontMatter.toc_max_heading_level}
          />
        )}
      </nav>
    </div>
  );
}
