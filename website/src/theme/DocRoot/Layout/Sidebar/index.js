import React, {useId} from 'react';
import clsx from 'clsx';
import {useDocsSidebar} from '@docusaurus/plugin-content-docs/client';
import {useLocation} from '@docusaurus/router';
import {ThemeClassNames, useThemeConfig, useWindowSize} from '@docusaurus/theme-common';
import DocSidebarContent from '@theme/DocSidebar/Desktop/Content';
import DocSidebarMobile from '@theme/DocSidebar/Mobile';
import {compactNavigationMaxWidth} from '../../../../navigation-breakpoints';
import styles from './styles.module.css';

export default function DocRootLayoutSidebar({sidebar, hiddenSidebarContainer, setHiddenSidebarContainer}) {
  const {pathname} = useLocation();
  const {name} = useDocsSidebar();
  const {docs: {sidebar: {hideable}}} = useThemeConfig();
  const size = useWindowSize({desktopBreakpoint: compactNavigationMaxWidth});
  const navigationId = useId();
  const action = hiddenSidebarContainer ? 'Show sidebar' : 'Hide sidebar';

  if (size === 'mobile') return <DocSidebarMobile sidebar={sidebar} path={pathname} />;

  return (
    <aside className={clsx(ThemeClassNames.docs.docSidebarContainer, styles.sidebar, hiddenSidebarContainer && styles.collapsed)}>
      {hideable && (
        <button
          type="button"
          className={clsx('clean-btn', styles.toggle)}
          aria-controls={navigationId}
          aria-expanded={!hiddenSidebarContainer}
          aria-label={action}
          title={action}
          onClick={() => setHiddenSidebarContainer(hidden => !hidden)}>
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
            strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <rect x="3" y="4" width="18" height="16" rx="2" />
            <path d="M9 4v16" />
            <path d={hiddenSidebarContainer ? 'm13 9 3 3-3 3' : 'm16 9-3 3 3 3'} />
          </svg>
        </button>
      )}
      <div id={navigationId} className={styles.navigation} inert={hiddenSidebarContainer}>
        <DocSidebarContent key={name} path={pathname} sidebar={sidebar} />
      </div>
    </aside>
  );
}
