import React, { useState } from 'react';
import clsx from 'clsx';
import useBaseUrl from '@docusaurus/useBaseUrl';
import styles from './PartnerCarousel.module.css';

export const PARTNERS = [
  ['Accenture', 'accenture'],
  ['Google Cloud', 'google', {transform: 'scale(1.2)', transformOrigin: 'top center'}],
  ['IBM', 'ibm'],
  ['EY', 'ey'],
  ['Box', 'box'],
  ['Deloitte', 'deloitte'],
  ['Replit', 'replit'],
  ['E.ON', 'eon'],
  ['Refold', 'refold'],
  ['ClickHouse', 'clickhouse'],
  ['SiftHub', 'sifthub'],
  ['Sprinto', 'sprinto'],
  ['Foundation AI', 'foundation-ai'],
  ['Writer', 'writer'],
  ['Torq', 'torq'],
  ['Corelight', 'corelight'],
  ['Chargebee', 'chargebee'],
  ['Saf3ai', 'saf3ai'],
  ['Rocketlane', 'rocketlane'],
  ['Rootly', 'rootly'],
  ['Infosys', 'infosys'],
  ['Onix', 'onix'],
  ['QBurst', 'qburst'],
  ['Statisfy', 'statisfy'],
  ['Hivekind', 'hivekind'],
  ['Sessionboard', 'sessionboard'],
  ['KeyValue', 'keyvalue'],
  ['Scality', 'scality'],
  ['Evalueserve', 'evalueserve'],
];

export default function PartnerCarousel() {
  const [paused, setPaused] = useState(false);
  const logoBase = useBaseUrl('/logos/partners/');
  return (
    <section className={clsx(styles.root, paused && styles.paused)} aria-label="Launch partners">
      <div className={styles.carousel}>
        <ul className={styles.track}>
          {[false, true].flatMap(hidden =>
            PARTNERS.map(([name, file, style]) => (
              <li key={`${hidden}-${file}`} aria-hidden={hidden || undefined}>
                <img src={`${logoBase}${file}.png`} alt={hidden ? '' : name} style={style} />
              </li>
            )),
          )}
        </ul>
      </div>
      <button
        type="button"
        className={styles.pauseButton}
        aria-pressed={paused}
        aria-label={paused ? 'Play logo carousel' : 'Pause logo carousel'}
        onClick={() => setPaused(value => !value)}
      >
        {paused ? '▶' : '❚❚'}
      </button>
    </section>
  );
}

