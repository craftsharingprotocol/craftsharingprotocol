import React, {useEffect, useRef} from 'react';
import Link from '@docusaurus/Link';
import {useBaseUrlUtils} from '@docusaurus/useBaseUrl';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import {usePluginData} from '@docusaurus/useGlobalData';
import {findFirstSidebarItemLink, useDoc, useDocsSidebar, useSidebarBreadcrumbs} from '@docusaurus/plugin-content-docs/client';
import DocBreadcrumbs from '@theme-original/DocBreadcrumbs';
import HomeBreadcrumbItem from '@theme/DocBreadcrumbs/Items/Home';
import DocBreadcrumbsStructuredData from '@theme/DocBreadcrumbs/StructuredData';
import styles from './styles.module.css';

function closeOnBlur(event) {
  if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) {
    event.currentTarget.open = false;
  }
}

function closeOnEscape(event) {
  if (event.key === 'Escape' && event.currentTarget.open) {
    event.preventDefault();
    event.currentTarget.open = false;
    event.currentTarget.querySelector('summary').focus();
  }
}

function BreadcrumbPicker({label, description, triggerClassName, children}) {
  const picker = useRef(null);
  const options = useRef(null);
  useEffect(() => {
    const details = picker.current;
    const menu = options.current;
    const viewport = window.visualViewport;
    function positionMenu() {
      if (!details.open) return;

      const gutter = 8;
      const viewportLeft = viewport?.offsetLeft ?? 0;
      const viewportWidth = viewport?.width ?? document.documentElement.clientWidth;
      menu.style.setProperty('--breadcrumb-menu-max-width', `${Math.max(0, viewportWidth - 2 * gutter)}px`);

      const menuBox = menu.getBoundingClientRect();
      const anchor = details.getBoundingClientRect();
      const naturalLeft = getComputedStyle(details).direction === 'rtl' ? anchor.right - menuBox.width : anchor.left;
      const left = Math.max(viewportLeft + gutter, Math.min(naturalLeft, viewportLeft + viewportWidth - menuBox.width - gutter));
      const previousShift = parseFloat(menu.style.translate) || 0;
      menu.style.translate = `${previousShift + left - menuBox.left}px`;
    }

    function closeOnOutsideClick(event) {
      if (!details.contains(event.target)) details.open = false;
    }

    const observer = new ResizeObserver(positionMenu);
    observer.observe(details);
    observer.observe(menu);
    details.addEventListener('toggle', positionMenu);
    window.addEventListener('resize', positionMenu);
    viewport?.addEventListener('resize', positionMenu);
    viewport?.addEventListener('scroll', positionMenu);
    document.addEventListener('pointerdown', closeOnOutsideClick);
    return () => {
      observer.disconnect();
      details.removeEventListener('toggle', positionMenu);
      window.removeEventListener('resize', positionMenu);
      viewport?.removeEventListener('resize', positionMenu);
      viewport?.removeEventListener('scroll', positionMenu);
      document.removeEventListener('pointerdown', closeOnOutsideClick);
    };
  }, []);

  return (
    <details ref={picker} className={styles.picker} onBlur={closeOnBlur} onKeyDown={closeOnEscape}>
      <summary className={triggerClassName} aria-label={description} title={description}><span>{label}</span></summary>
      <ul ref={options} className={styles.options} onClick={event => {
        if (event.target.closest('a')) picker.current.open = false;
      }}>
        {children}
      </ul>
    </details>
  );
}

function SpecificationVersion({page, versions}) {
  const active = versions.find(version => version.id === page.version);
  if (versions.length === 1) return <span className={styles.status}>{active.label}</span>;
  return (
    <BreadcrumbPicker label={active.label} description={'Specification version, ' + active.label} triggerClassName={styles.trigger}>
      {versions.map(version => {
        const selected = version === active;
        const target = version.pages[page.file];
        return (
          <li key={version.id} className={version.id === 'draft' ? styles.draftOption : undefined}>
            <Link className={styles.option} to={target ?? version.overview} aria-current={selected ? 'page' : undefined}>
              <span aria-hidden="true" className={styles.check}>{selected ? '✓' : ''}</span>
              <span>{version.label}</span>
              {version.latest && <span className={styles.note}>Latest release</span>}
              {!target && <span className={styles.note}>Open overview</span>}
            </Link>
          </li>
        );
      })}
    </BreadcrumbPicker>
  );
}

function hasPage(item) {
  return item.href && !item.unlisted && !item.linkUnlisted;
}

function childPage(item) {
  const href = findFirstSidebarItemLink(item);
  return href ? [{label: item.label, href}] : [];
}

function BreadcrumbItem({item, pages = [], permalink, className = '', children}) {
  return (
    <li className={`breadcrumbs__item ${className}`}>
      {children}
      {pages.length > 0 ? (
        <BreadcrumbPicker label={item.label} description={item.label + ' pages'} triggerClassName={`breadcrumbs__link ${styles.categoryTrigger}`}>
          {pages.map(page => <BreadcrumbOption key={page.href} item={page} permalink={permalink} />)}
        </BreadcrumbPicker>
      ) : item.href && !item.linkUnlisted ? (
        <Link className="breadcrumbs__link" href={item.href}>{item.label}</Link>
      ) : (
        <span className="breadcrumbs__link">{item.label}</span>
      )}
    </li>
  );
}

function BreadcrumbOption({item, permalink, className}) {
  return (
    <li className={className}>
      {item.href ? (
        <Link className={styles.option} to={item.href} aria-current={item.href === permalink ? 'page' : undefined}>
          {item.label}
        </Link>
      ) : <span className={styles.option}>{item.label}</span>}
    </li>
  );
}

export default function SectionBreadcrumbs(props) {
  const {metadata} = useDoc();
  const sidebar = useDocsSidebar();
  const breadcrumbs = useSidebarBreadcrumbs();
  const {pagesByRoute, versions} = usePluginData('csp-spec-schemas');
  const {siteConfig} = useDocusaurusContext();
  const {withBaseUrl} = useBaseUrlUtils();
  const page = pagesByRoute[metadata.permalink];
  const {documentationSections} = siteConfig.customFields;
  const match = documentationSections[metadata.sidebar];
  if ((!page && !match) || !breadcrumbs) return <DocBreadcrumbs {...props} />;

  const section = {
    type: 'link',
    ...(page
      ? {label: documentationSections.specification.label, href: page.overview}
      : {label: match.label, href: withBaseUrl(match.to)}),
  };
  const sectionPages = page
    ? (sidebar?.items.filter(hasPage) ?? [])
    : sidebar?.name === 'documentation'
      ? sidebar.items.filter(item => hasPage(item) && (item.type === 'category' || item.href === section.href))
      : [];
  const last = breadcrumbs.at(-1);
  const trail = last?.type === 'category' && last.href === metadata.permalink && last.items.some(item => childPage(item).length)
    ? breadcrumbs
    : breadcrumbs.slice(0, -1);
  const middle = trail.slice(0, -1);
  const parent = trail.at(-1);

  return (
    <>
      <DocBreadcrumbsStructuredData breadcrumbs={[section, ...breadcrumbs]} />
      <nav key={metadata.permalink} className={`theme-doc-breadcrumbs ${styles.navigation}`} aria-label="Breadcrumbs">
        <ul className={`breadcrumbs ${middle.length > 1 ? styles.deepTrail : ''}`}>
          <HomeBreadcrumbItem />
          <BreadcrumbItem
            className={page ? styles.specificationSection : middle.length ? styles.section : undefined}
            item={section}
            pages={!parent && sectionPages.length > 1 ? sectionPages : []}
            permalink={metadata.permalink}>
            {page && <SpecificationVersion page={page} versions={versions} />}
          </BreadcrumbItem>
          {middle.length > 0 && (
            <li className={`breadcrumbs__item ${styles.overflow}`}>
              <BreadcrumbPicker label="…" description="Show breadcrumb levels" triggerClassName={`breadcrumbs__link ${styles.overflowToggle}`}>
                {!page && <BreadcrumbOption item={section} className={styles.overflowSection} />}
                {middle.map((item, index) => (
                  <BreadcrumbOption key={index} item={hasPage(item) ? item : childPage(item)[0] ?? {label: item.label}} />
                ))}
              </BreadcrumbPicker>
            </li>
          )}
          {middle.map((item, index) => (
            <BreadcrumbItem key={index} className={styles.middle} item={item} />
          ))}
          {parent && (
            <BreadcrumbItem
              item={parent}
              pages={parent.type === 'category' ? parent.items.flatMap(childPage) : []}
              permalink={metadata.permalink}
            />
          )}
        </ul>
      </nav>
    </>
  );
}
