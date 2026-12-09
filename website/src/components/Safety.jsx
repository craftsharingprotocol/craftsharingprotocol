import React from 'react';
import Link from '@docusaurus/Link';
import styles from './Safety.module.css';

const ITEMS = [
  {
    title: 'You approve every destination',
    iconPath: 'M22 12a10 10 0 1 0-20 0 10 10 0 0 0 20 0Zm-14 0 3 3 5-6',
    text: 'Nothing is shared until a person approves where it goes. Each new store needs its own review.',
  },
  {
    title: 'Every craft is verified',
    iconPath: 'M12 22s8-3.5 8-10V5l-8-3-8 3v7c0 6.5 8 10 8 10Zm-3-10 2 2 4-4',
    text: (
      <>
        Imported crafts are <Link to="/specification/data-model">checked against their digest</Link>,
        so you always get the exact revision that was published.
      </>
    ),
  },
  {
    title: 'Audited on your side',
    iconPath: 'M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0Zm-1.8 4.2 4.8 4.8',
    text: 'Crafts are audited on your side before an agent loads them, and shared copies are checked for secrets and prompt injection.',
  },
  {
    title: 'Nothing runs or changes on its own',
    iconPath: 'M7 11V8a5 5 0 0 1 10 0v3M6 11h12a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1Z',
    text: 'Attachments never run automatically, and a newer revision is an offer, never an automatic replacement.',
  },
];

export default function Safety() {
  return (
    <div className={styles.safety}>
      <div className={styles.grid}>
        {ITEMS.map(({ title, iconPath, text }) => (
          <div key={title} className={styles.item}>
            <span className={styles.icon} aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" focusable="false">
                <path d={iconPath} />
              </svg>
            </span>
            <div>
              <h3>{title}</h3>
              <p>{text}</p>
            </div>
          </div>
        ))}
      </div>
      <p className={styles.note}>
        <strong>Is it stable?</strong>
        <span>
          Not yet. The <Link to="/specification">specification</Link> is a pre-release draft at
          v0.19, so expect changes before the first release. The{' '}
          <Link to="/specification/ROADMAP">roadmap</Link> lists what is planned.
        </span>
      </p>
    </div>
  );
}
