import React from 'react';
import clsx from 'clsx';
import useBaseUrl from '@docusaurus/useBaseUrl';
import styles from './HowItWorks.module.css';

function TeamIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d={TEAM_ICON_PATH} />
    </svg>
  );
}

const HOW_STEPS = [
  {
    title: 'You correct the agent',
    text: 'It drafted a UK launch email. You reply with what works for UK buyers.',
  },
  {
    title: 'The plugin spots the lesson',
    text: 'It offers the correction as a craft hint, with a note on when it applies.',
  },
  {
    title: 'You decide',
    text: 'Create, Copy, or Ignore. Nothing is saved or shared until you choose.',
  },
];

const TEAM_ICON_PATH = 'M9 11.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7ZM3 20a6 6 0 0 1 12 0M17 11.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5ZM16 14.5a5 5 0 0 1 5 5.5';

function Shot({ src, ratio, crop, alt, label, marks }) {
  return (
    <div className={styles.howCol}>
      <div className={styles.howLabel}>{label}</div>
      <div className={styles.howFrame} style={{ aspectRatio: ratio }}>
        <div className={styles.howCrop}>
          <img className={styles.howImg} style={crop} src={src} alt={alt} loading="lazy" />
        </div>
        {marks.map(({ box, badge, number, purple }) => (
          <React.Fragment key={number}>
            <span
              className={clsx(styles.howBox, purple && styles.howBoxPurple)}
              style={box}
              aria-hidden="true"
            />
            <span className={styles.howBadge} style={badge} aria-hidden="true">{number}</span>
          </React.Fragment>
        ))}
      </div>
    </div>
  );
}

export default function HowItWorks() {
  const screenshot = useBaseUrl('/csp-craft-hints.webp');
  return (
    <div className={styles.how}>
      <div className={styles.howStage}>
        <Shot
          src={screenshot}
          ratio="720/96"
          crop={{ width: '199.2%', left: '-23.6%', top: '-85.4%' }}
          label="In your agent"
          alt="A user message in the agent: This needs correction. Two things we learnt the hard way for the UK market: lead with a customer proof point, and keep the tone dry with no hype."
          marks={[{
            number: 1,
            box: { left: '2.8%', top: '13.5%', width: '93.3%', height: '72.9%' },
            badge: { left: '2.8%', top: '13.5%' },
          }]}
        />
        <div className={styles.howArrow} aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" width="28" height="28" focusable="false">
            <path d="M5 12h14M13 6l6 6-6 6" />
          </svg>
        </div>
        <Shot
          src={screenshot}
          ratio="465/330"
          crop={{ width: '308.4%', left: '-203.2%', top: '-18.8%' }}
          label="In the craft hints panel"
          alt="A craft hint card proposing the lesson: lead UK enterprise launch emails with a named customer proof point and keep the tone dry. It has Create, Copy and Ignore buttons."
          marks={[
            {
              number: 2,
              box: { left: '4.3%', top: '9.4%', width: '90.3%', height: '76.4%' },
              badge: { left: 'calc(4.3% - 14px)', top: '9.4%' },
            },
            {
              number: 3,
              purple: true,
              box: { left: '6.5%', top: '71.8%', width: '49%', height: '10.3%' },
              badge: { left: '59.5%', top: '77%' },
            },
          ]}
        />
      </div>
      <ol className={styles.howSteps}>
        {HOW_STEPS.map(({ title, text }, index) => (
          <li key={title}>
            <span className={styles.howNum} aria-hidden="true">{index + 1}</span>
            <div>
              <strong>{title}</strong>
              <p>{text}</p>
            </div>
          </li>
        ))}
      </ol>
      <div className={styles.howReuse}>
        <span className={styles.howReuseIcon} aria-hidden="true">
          <TeamIcon />
        </span>
        <p>
          <strong>Then every agent can reuse it.</strong> The next time anyone on your team drafts a
          UK launch email, their agent finds this craft and follows it. Nobody repeats the
          correction.
        </p>
      </div>
    </div>
  );
}
