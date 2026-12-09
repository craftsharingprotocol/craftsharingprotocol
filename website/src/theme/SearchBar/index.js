import React, {useEffect, useId, useRef} from 'react';
import Link from '@docusaurus/Link';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import {useHistory} from '@docusaurus/router';
import SearchBar from '@theme-original/SearchBar';
import IconClose from '@theme/Icon/Close';
import {compactNavigationMaxWidth} from '../../navigation-breakpoints';
import styles from './styles.module.css';

const desktopQuery = `(min-width: ${compactNavigationMaxWidth + 1}px)`;

function openSearch(dialog) {
  if (!dialog.open) {
    if (window.matchMedia(desktopQuery).matches) dialog.show();
    else dialog.showModal();
  }
  dialog.querySelector('input').focus();
}

export default function NavbarSearch(props) {
  const trigger = useRef(null);
  const panel = useRef(null);
  const history = useHistory();
  const {siteConfig: {customFields: {searchSuggestions}}} = useDocusaurusContext();
  const suggestionsId = useId();

  useEffect(() => {
    const dialog = panel.current;
    const desktop = window.matchMedia(desktopQuery);
    const viewport = window.visualViewport;
    function resize() {
      dialog.style.setProperty('--search-height', viewport.height + 'px');
    }
    if (viewport) {
      resize();
      viewport.addEventListener('resize', resize);
    }
    function onBreakpointChange() {
      if (!dialog.open) return;
      dialog.close();
      openSearch(dialog);
    }
    function onKeyDown(event) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        openSearch(dialog);
      } else if (event.key === 'Escape' && dialog.open && !dialog.matches(':modal')) {
        event.preventDefault();
        dialog.close();
      }
    }
    function onPointerDown(event) {
      if (dialog.open && !dialog.matches(':modal') &&
          !dialog.contains(event.target) && !trigger.current.contains(event.target)) {
        dialog.close();
      }
    }
    desktop.addEventListener('change', onBreakpointChange);
    document.addEventListener('keydown', onKeyDown, true);
    document.addEventListener('pointerdown', onPointerDown, true);
    const stopListening = history.listen(() => dialog.close());
    return () => {
      stopListening();
      viewport?.removeEventListener('resize', resize);
      desktop.removeEventListener('change', onBreakpointChange);
      document.removeEventListener('keydown', onKeyDown, true);
      document.removeEventListener('pointerdown', onPointerDown, true);
    };
  }, [history]);

  return (
    <>
      <button
        ref={trigger}
        type="button"
        className={styles.open}
        aria-label="Search"
        aria-haspopup="dialog"
        onClick={() => {
          if (panel.current.open) panel.current.close();
          else openSearch(panel.current);
        }}
      />
      <dialog ref={panel} aria-label="Search documentation" className={styles.dialog}>
        <div className={styles.toolbar}>
          <SearchBar {...props} />
          <button type="button" className={styles.close} aria-label="Close search" title="Close search"
            onClick={() => panel.current.close()}>
            <IconClose width={15} height={15} aria-hidden="true" />
          </button>
        </div>
        <nav className={styles.suggestions} aria-labelledby={suggestionsId}>
          <p id={suggestionsId}>Suggested pages</p>
          {searchSuggestions.map(({label, to}) => (
            <Link key={to} to={to} onClick={() => panel.current.close()}>{label}</Link>
          ))}
        </nav>
      </dialog>
    </>
  );
}
