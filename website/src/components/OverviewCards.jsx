import React from 'react';
import clsx from 'clsx';
import Link from '@docusaurus/Link';
import useBaseUrl from '@docusaurus/useBaseUrl';
import StoreMark from '@site/static/logos/concepts/csp-store-mark.svg';
import styles from './OverviewCards.module.css';

const FEATURED_ROUTE = '/implementations/agent-kit';

const LINE_ICONS = {
  '/implementations/cli/overview': 'M5 5h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Zm2 4 3 3-3 3m6 0h4',
  'data-model': 'm12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5',
  protocol: 'M4 8h16m-4-4 4 4-4 4M20 16H4m4-4-4 4 4 4',
  'client-requirements': 'M9 4h6v2H9zM9 5H6a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1h-3m-6 8 2 2 4-4',
};

function CardIcon({to, logo}) {
  if (to === '/implementations/backends') return <StoreMark aria-hidden="true" focusable="false" />;
  const path = LINE_ICONS[to] ?? (to.startsWith('/specification/') && LINE_ICONS[to.split('/').at(-1)]);
  if (!path) return <img src={logo} alt="" width="40" height="40" />;
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d={path} />
    </svg>
  );
}

export default function OverviewCards({entries, action}) {
  const logo = useBaseUrl('/logos/implementation/csp-implementation-icon.svg');
  const stacked = entries.length > 1 && entries.some(({to}) => to === FEATURED_ROUTE);
  return (
    <>
      <ul className={clsx(styles.cards, stacked && styles.stacked)}>
        {entries.map(({title, to, description}) => (
          <li key={to} className={stacked && to === FEATURED_ROUTE ? styles.featured : undefined}>
            {stacked && to === FEATURED_ROUTE ? (
              <Link to={to} className={styles.featuredCard} aria-label={title}>
                <span className={styles.featuredHeader}>
                  <img src={logo} alt="" width="72" height="72" />
                  <span className={styles.featuredTitle}>{title}</span>
                </span>
                <span className={styles.featuredArrow} aria-hidden="true">→</span>
                <p className={styles.featuredDescription}>{description}</p>
              </Link>
            ) : (
              <Link to={to} className={styles.card}>
                <div className={styles.cardTop}>
                  <CardIcon to={to} logo={logo} />
                  <span className={styles.arrow} aria-hidden="true">→</span>
                </div>
                <h2 className={styles.title}>{title}</h2>
                <p className={styles.description}>{description}</p>
              </Link>
            )}
          </li>
        ))}
      </ul>
      {action && <p><Link className="button button--primary" to={action.to}>{action.title}</Link></p>}
    </>
  );
}
