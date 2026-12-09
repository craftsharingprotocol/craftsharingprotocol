import React, {useEffect, useRef, useState} from 'react';
import {matchPath, useLocation} from '@docusaurus/router';
import {useBaseUrlUtils} from '@docusaurus/useBaseUrl';
import {useActiveDocContext} from '@docusaurus/plugin-content-docs/client';
import {useThemeConfig, useWindowSize} from '@docusaurus/theme-common';
import {useNavbarMobileSidebar, useNavbarSecondaryMenu} from '@docusaurus/theme-common/internal';
import {compactNavigationMaxWidth} from '../../../../navigation-breakpoints';

export default function MobileSidebarLayout({header, primaryMenu}) {
  const {shown, toggle} = useNavbarMobileSidebar();
  const size = useWindowSize({desktopBreakpoint: compactNavigationMaxWidth});
  const {content} = useNavbarSecondaryMenu();
  const {pathname} = useLocation();
  const {withBaseUrl} = useBaseUrlUtils();
  const {navbar} = useThemeConfig();
  const {activeDoc} = useActiveDocContext();
  const section = navbar.items.find(item => item.type === 'docSidebar'
    ? item.sidebarId === activeDoc?.sidebar
    : item.to && matchPath(pathname, {
      path: withBaseUrl(item.to), exact: item.exact,
    }));
  const drawer = useRef(null);
  const panel = useRef(null);
  const mainHeading = useRef(null);
  const [showMain, setShowMain] = useState(false);

  useEffect(() => {
    if (shown && size === 'desktop') toggle();
  }, [shown, size, toggle]);

  useEffect(() => {
    if (!shown) {
      setShowMain(false);
      return;
    }
    const sidebar = drawer.current;
    const opener = sidebar.closest('.navbar').querySelector('.navbar__toggle');
    panel.current.scrollTop = 0;
    sidebar.querySelector('.navbar-sidebar__close').focus({preventScroll: true});
    return () => {
      if (sidebar.contains(document.activeElement)) opener?.focus({preventScroll: true});
    };
  }, [shown]);

  useEffect(() => {
    if (shown && showMain) {
      panel.current.scrollTop = 0;
      mainHeading.current.focus({preventScroll: true});
    }
  }, [shown, showMain]);

  function onKeyDown(event) {
    if (event.key === 'Escape') {
      event.preventDefault();
      toggle();
    }
  }

  return (
    <div ref={drawer} className="navbar-sidebar" onKeyDown={onKeyDown}>
      {header}
      <div className="navbar-sidebar__items">
        <div ref={panel} className="navbar-sidebar__item menu">
          {content && !showMain ? (
            <>
              <button type="button" className="clean-btn menu__link mobile-menu-back" onClick={() => setShowMain(true)}>
                Main menu
              </button>
              <div className="mobile-section-menu" role="group" aria-labelledby="mobile-section-navigation">
                <p id="mobile-section-navigation" className="mobile-menu-heading">{section?.label ?? 'In this section'}</p>
                {content}
              </div>
            </>
          ) : (
            <div role="group" aria-labelledby="mobile-site-navigation">
              <p ref={mainHeading} id="mobile-site-navigation" className="mobile-menu-heading" tabIndex={-1}>Main menu</p>
              {primaryMenu}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
