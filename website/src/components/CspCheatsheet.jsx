import React from 'react';
import useBaseUrl from '@docusaurus/useBaseUrl';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import pluginManifest from '../../../implementations/plugins/csp/.claude-plugin/plugin.json';
import { buildCheatsheetScene } from './csp-cheatsheet-data.mjs';
import styles from './CspCheatsheet.module.css';

function RichText({ segments, monoColor }) {
  return segments.map((segment, index) => {
    if (segment.mono) {
      return <code key={index} style={{ color: segment.fill || monoColor }}>{segment.t}</code>;
    }
    if (segment.b) {
      return <strong key={index}>{segment.t}</strong>;
    }
    return <React.Fragment key={index}>{segment.t}</React.Fragment>;
  });
}

function CommandChip({ chip }) {
  const prompt = chip.kind === 'agent' ? '›' : '$';
  const tokens = chip.text.split(' ');

  return (
    <span className={styles.commandChip}>
      <span className={chip.kind === 'agent' ? styles.agentPrompt : styles.shellPrompt} aria-hidden="true">
        {prompt}
      </span>
      <code>
        {tokens.map((token, index) => (
          <React.Fragment key={`${token}-${index}`}>
            {index > 0 && ' '}
            <span className={index === 0 ? styles.commandName : token.startsWith('-') ? styles.commandFlag : undefined}>
              {token}
            </span>
          </React.Fragment>
        ))}
      </code>
    </span>
  );
}

function SectionHeader({ number, children, hint }) {
  return (
    <div className={styles.sectionHeader}>
      <span className={styles.sectionNumber}>{number}</span>
      <h3>{children}</h3>
      {hint && <span className={styles.sectionHint}>{hint}</span>}
    </div>
  );
}

function Lines({ lines }) {
  return (
    <p className={styles.lines}>
      {lines.map((line) => <span key={line}>{line}</span>)}
    </p>
  );
}

function LoopIcon({ shapes }) {
  return (
    <svg className={styles.loopIcon} viewBox="-10 -10 20 20" aria-hidden="true">
      {shapes.map((shape, index) => React.createElement(shape.type, { ...shape.attrs, key: index }))}
    </svg>
  );
}

export default function CspCheatsheet() {
  const logoUrl = useBaseUrl('/logos/implementation/csp-implementation-icon.svg');
  const { repository } = useDocusaurusContext().siteConfig.customFields;
  const { canvas, footer, icons, metrics, palette, sections, title } = buildCheatsheetScene({
    version: pluginManifest.version,
    repository,
  });
  const sceneStyle = {
    '--sheet-width': `${canvas.width}px`,
    '--sheet-margin': `${canvas.margin}px`,
    '--column-gap': `${canvas.columnGap}px`,
    '--card-radius': `${metrics.cardRadius}px`,
    '--accent-width': `${metrics.accentWidth}px`,
    '--chip-height': `${metrics.chipHeight}px`,
    '--chip-padding': `${metrics.chipPadding}px`,
    '--chip-font-size': `${metrics.chipFontSize}px`,
    '--icon-size': `${metrics.iconSize}px`,
    '--loop-card-height': `${sections.loop.card.height}px`,
    '--extra-card-height': `${sections.extras.card.height}px`,
    '--sheet-bg': palette.bg,
    '--card-bg': palette.card,
    '--card-border': palette.cardBdr,
    '--text': palette.title,
    '--body': palette.body,
    '--muted': palette.subtitle,
    '--rule': palette.rule,
    '--slate': palette.slate,
    '--hook-text': palette.hookText,
    '--hook-stroke': palette.hookStroke,
    '--chip-bg': palette.chipBg,
    '--chip-text': palette.chipText,
    '--chip-command': palette.chipCmd,
    '--chip-flag': palette.chipFlag,
    '--chip-shell': palette.chipShell,
    '--chip-agent': palette.chipInAgent,
  };

  return (
    <article className={styles.sheet} style={sceneStyle} aria-labelledby="csp-cheatsheet-title">
      <header className={styles.titleBlock}>
        <img className={styles.logo} src={logoUrl} alt="" />
        <h2 id="csp-cheatsheet-title">{title.text}</h2>
        <span className={styles.version}>{title.version}</span>
        <p className={styles.tagline}>{title.tagline}</p>
        <p className={styles.definitions}>
          {title.definitions.map((line, index) => (
            <span key={index} className={styles.definitionLine}><RichText segments={line} /></span>
          ))}
        </p>
      </header>

      <section>
        <SectionHeader
          number={sections.install.number}
          hint={(
            <span className={styles.legend}>
              <code>$</code> {sections.install.legend.shell} <code className={styles.agentLegend}>›</code> {sections.install.legend.agent}
            </span>
          )}
        >
          {sections.install.label}
        </SectionHeader>
        <ol className={`${styles.card} ${styles.installCard}`} style={{ '--accent': sections.install.card.accent }}>
          {sections.install.items.map((step, index) => (
            <li key={index}>
              <span className={styles.stepNumber}>{index + 1}</span>
              <div className={styles.stepContent}>
                <div className={styles.commandRow}>
                  {step.chips.map((chip, chipIndex) => (
                    chip.sep
                      ? <span className={styles.separator} key={chipIndex}>{chip.sep}</span>
                      : <CommandChip chip={chip} key={chip.text} />
                  ))}
                </div>
                {step.note.map((line, lineIndex) => (
                  <p className={styles.note} key={lineIndex}><RichText segments={line} monoColor={palette.slate} /></p>
                ))}
              </div>
            </li>
          ))}
        </ol>
      </section>

      <section>
        <SectionHeader number={sections.loop.number}>{sections.loop.label}</SectionHeader>
        <div className={styles.cardGrid}>
          {sections.loop.items.map((item) => (
            <div className={`${styles.card} ${styles.loopCard}`} style={{ '--accent': item.color }} key={item.name}>
              <div className={styles.loopTitle} style={{ color: item.color }}>
                <LoopIcon shapes={icons[item.icon]} />
                <h4>{item.name}</h4>
              </div>
              <Lines lines={item.lines} />
              <CommandChip chip={{ kind: 'agent', text: item.cmd }} />
            </div>
          ))}
        </div>
      </section>

      <section>
        <SectionHeader number={sections.extras.number}>{sections.extras.label}</SectionHeader>
        <div className={styles.cardGrid}>
          {sections.extras.items.map((item) => (
            <div className={`${styles.card} ${styles.extraCard}`} style={{ '--accent': item.color }} key={item.cmd}>
              <CommandChip chip={{ kind: 'agent', text: item.cmd }} />
              <Lines lines={item.lines} />
            </div>
          ))}
        </div>
      </section>

      <section>
        <SectionHeader number={sections.cli.number}>{sections.cli.label}</SectionHeader>
        <div className={`${styles.card} ${styles.cliCard}`} style={{ '--accent': sections.cli.card.accent }}>
          {sections.cli.items.map((item) => (
            <span className={styles.cliItem} key={item.cmd}>
              {item.label}<CommandChip chip={{ kind: 'shell', text: item.cmd }} />
            </span>
          ))}
        </div>
      </section>

      <section>
        <SectionHeader number={sections.context.number}>{sections.context.label}</SectionHeader>
        <div className={`${styles.card} ${styles.contextCard}`} style={{ '--accent': sections.context.card.accent }}>
          <div className={styles.contextGrid}>
            {sections.context.items.map((item) => (
              <div className={styles.contextItem} key={item.label}>
                <h4><span style={{ background: item.dot }} aria-hidden="true" />{item.label}</h4>
                {item.lines.map((line, index) => (
                  <p key={index}><RichText segments={line} monoColor={palette.hookText} /></p>
                ))}
              </div>
            ))}
          </div>
        </div>
      </section>

      <footer className={styles.footer}>
        <span>{footer.credit}</span>
      </footer>
    </article>
  );
}
