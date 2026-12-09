import React, {useEffect, useRef, useState} from 'react';
import Link from '@docusaurus/Link';
import {useColorMode} from '@docusaurus/theme-common';
import IconLightMode from '@theme/Icon/LightMode';
import {compactNavigationMaxWidth, mobileUtilityOverflowMaxWidth, utilityOverflowMaxWidth} from '../../../navigation-breakpoints';
import styles from './styles.module.css';

const utilityViewport = `(max-width: ${mobileUtilityOverflowMaxWidth}px), (min-width: ${compactNavigationMaxWidth + 1}px) and (max-width: ${utilityOverflowMaxWidth}px)`;

function UtilityDisclosure({links}) {
  const picker = useRef(null);
  const trigger = useRef(null);
  const [expanded, setExpanded] = useState(false);
  const {colorMode, setColorMode} = useColorMode();

  useEffect(() => {
    const details = picker.current;
    const viewport = window.matchMedia(utilityViewport);
    const close = () => { details.open = false; };
    function closeOutside(event) {
      if (!details.contains(event.target)) close();
    }
    document.addEventListener('pointerdown', closeOutside);
    viewport.addEventListener('change', close);
    return () => {
      document.removeEventListener('pointerdown', closeOutside);
      viewport.removeEventListener('change', close);
    };
  }, []);

  function closeAndFocus() {
    picker.current.open = false;
    trigger.current.focus({preventScroll: true});
  }

  function onKeyDown(event) {
    if (event.key === 'Escape' && picker.current.open) {
      event.preventDefault();
      closeAndFocus();
    }
  }

  function onBlur(event) {
    if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) {
      picker.current.open = false;
    }
  }

  return (
    <details ref={picker} className={styles.disclosure}
      onToggle={event => setExpanded(event.currentTarget.open)}
      onBlur={onBlur} onKeyDown={onKeyDown}>
      <summary ref={trigger} role="button" aria-label="More options" aria-expanded={expanded}>
        <svg width="20" height="20" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
          <circle cx="4" cy="10" r="1.75" />
          <circle cx="10" cy="10" r="1.75" />
          <circle cx="16" cy="10" r="1.75" />
        </svg>
      </summary>
      <div className={styles.options}>
        {links.map(({href, label, className}) => (
          <Link key={href} href={href} className={className} onClick={closeAndFocus}>{label}</Link>
        ))}
        <button type="button" onClick={() => {
          setColorMode(colorMode === 'dark' ? 'light' : 'dark');
          closeAndFocus();
        }}>
          <IconLightMode aria-hidden="true" />
          Change theme
        </button>
      </div>
    </details>
  );
}

export default function NavbarUtilities({mobile, links}) {
  return mobile ? null : <UtilityDisclosure links={links} />;
}
