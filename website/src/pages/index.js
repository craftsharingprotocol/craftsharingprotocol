import React, { useEffect, useRef, useState } from 'react';
import clsx from 'clsx';
import Layout from '@theme/Layout';
import Link from '@docusaurus/Link';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import useBaseUrl from '@docusaurus/useBaseUrl';
import CraftMark from '@site/static/logos/concepts/csp-craft-mark.svg';
import ReportMark from '@site/static/logos/concepts/csp-report-mark.svg';
import StoreMark from '@site/static/logos/concepts/csp-store-mark.svg';
import PartnerCarousel from '../components/PartnerCarousel';
import styles from './index.module.css';

const RELEASE_VERSION = '0.19.0';
const RELEASE_LABEL = 'v0.19';
const SEARCH_ICON_PATH = 'M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0Zm-1.8 4.2 4.8 4.8';
const UPLOAD_ICON_PATH = 'M12 16V4m-5 5 5-5 5 5M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3';

const CRAFT_ANATOMY = [
  {
    title: 'What it says',
    description: 'The Craft document: the Markdown an agent reads',
    iconPath: 'M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9Zm0 0v7h7M8 13h8m-8 4h6',
    wide: true,
  },
  {
    title: 'When to use it',
    description: 'Applicability and exclusions',
    iconPath: 'M22 12a10 10 0 1 0-20 0 10 10 0 0 0 20 0Zm-6-4-2 6-6 2 2-6 6-2Z',
  },
  {
    title: 'What supports it',
    description: 'Evidence and provenance',
    iconPath: 'M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9Zm0 0v7h7m-11 6 2 2 4-4',
  },
  {
    title: 'What it took',
    description: 'Effort spent developing and validating the Craft',
    iconPath: 'M22 12a10 10 0 1 0-20 0 10 10 0 0 0 20 0ZM12 6v6l4 2',
  },
  {
    title: 'What comes with it',
    description: 'Optional supporting assets',
    iconPath: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z',
  },
];

const TOC = [
  { id: 'why', label: 'Overview' },
  { id: 'data-model', label: 'Data model' },
  { id: 'craft', label: 'What is a Craft?' },
  { id: 'protocol', label: 'Protocol' },
  { id: 'smart-endpoints', label: 'Smart endpoints' },
  { id: 'backends', label: 'Backends' },
  { id: 'build', label: 'Build with CSP' },
  { id: 'agent-kit', label: 'Agent Kit' },
  { id: 'ecosystem', label: 'Ecosystem' },
  { id: 'agents', label: 'For agents' },
];

function revealActiveSection(list) {
  const link = list.querySelector('[aria-current="location"]');
  if (!link || list.scrollWidth <= list.clientWidth) return;

  const viewport = list.getBoundingClientRect();
  const selected = link.getBoundingClientRect();
  if (selected.left < viewport.left || selected.right > viewport.right) {
    list.scrollBy({ left: selected.left + selected.width / 2 - viewport.left - viewport.width / 2 });
  }
}

function TableOfContents() {
  const navRef = useRef(null);
  const [active, setActive] = useState(TOC[0].id);

  useEffect(() => {
    const nav = navRef.current;
    const list = nav.querySelector('ul');
    const sections = TOC.map(({ id }) => document.getElementById(id)).filter(Boolean).reverse();
    let frame;

    function updateActive() {
      frame = undefined;
      const readingLine = nav.getBoundingClientRect().bottom + 12;
      const section = sections.find(element => element.getBoundingClientRect().top <= readingLine);
      setActive(section?.id ?? TOC[0].id);
    }

    function scheduleUpdate() {
      if (frame === undefined) frame = window.requestAnimationFrame(updateActive);
    }

    function updateOverflow() {
      const offset = Math.abs(list.scrollLeft);
      nav.toggleAttribute('data-more-before', offset > 1);
      nav.toggleAttribute('data-more-after', list.scrollWidth - list.clientWidth - offset > 1);
    }

    const observer = new ResizeObserver(() => {
      revealActiveSection(list);
      updateOverflow();
      scheduleUpdate();
    });
    observer.observe(list);
    list.addEventListener('scroll', updateOverflow, { passive: true });
    window.addEventListener('scroll', scheduleUpdate, { passive: true });

    const target = sections.find(element => `#${element.id}` === window.location.hash);
    const navigation = window.performance.getEntriesByType('navigation')[0];
    if (target && (navigation?.type === 'navigate' || window.scrollY === 0)) {
      target.scrollIntoView();
    }

    updateOverflow();
    scheduleUpdate();

    return () => {
      observer.disconnect();
      list.removeEventListener('scroll', updateOverflow);
      window.removeEventListener('scroll', scheduleUpdate);
      if (frame !== undefined) window.cancelAnimationFrame(frame);
    };
  }, []);

  useEffect(() => {
    revealActiveSection(navRef.current.querySelector('ul'));
  }, [active]);

  return (
    <nav ref={navRef} className={styles.toc} aria-label="Sections">
      <ul>
        {TOC.map(({ id, label }) => (
          <li key={id}>
            <a
              href={`#${id}`}
              aria-current={active === id ? 'location' : undefined}
              className={active === id ? styles.tocActive : undefined}
            >
              {label}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}

function Section({ id, eyebrow, title, intro, action, compact, children }) {
  return (
    <section id={id} className={styles.band}>
      <div className={clsx(styles.section, styles.sectionLayout, compact && styles.sectionCompact)}>
        <header className={styles.sectionIntro}>
          {eyebrow && <div className={styles.sectionEyebrow}>{eyebrow}</div>}
          <h2 className={styles.sectionTitle}>{title}</h2>
          {intro && <p className={styles.sectionBody}>{intro}</p>}
        </header>
        <div className={styles.sectionDetails}>{children}</div>
        {action && <div className={styles.sectionAction}>{action}</div>}
      </div>
    </section>
  );
}

function LandingIcon({ path }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={path} />
    </svg>
  );
}

function SectionRow({ title, iconPath, mark: Mark, children }) {
  return (
    <article className={styles.sectionRow}>
      <h3>
        {Mark ? <Mark aria-hidden="true" focusable="false" /> : <LandingIcon path={iconPath} />}
        {title}
      </h3>
      <p>{children}</p>
    </article>
  );
}

function CtaButtons() {
  return (
    <div className={styles.heroCtas}>
      <Link className={clsx('button', styles.actionButton, styles.primaryAction)} to="/developer-tools">
        Build with CSP
      </Link>
      <Link className={clsx('button', styles.actionButton, styles.secondaryAction)} to="/implementations/agent-kit">
        Try the implementation
      </Link>
    </div>
  );
}

function CraftAnatomy() {
  return (
    <figure className={styles.anatomy} aria-labelledby="craft-anatomy-title">
      <figcaption id="craft-anatomy-title" className={styles.anatomyHeading}>
        <CraftMark aria-hidden="true" focusable="false" />
        Craft anatomy
      </figcaption>
      <dl className={styles.anatomyList}>
        {CRAFT_ANATOMY.map(({ title, description, iconPath, wide }) => (
          <div key={title} className={wide ? styles.anatomyWide : undefined}>
            <dt><LandingIcon path={iconPath} />{title}</dt>
            <dd>{description}</dd>
          </div>
        ))}
      </dl>
    </figure>
  );
}

function Hero() {
  const {siteConfig: {customFields: {licenseUrl}}} = useDocusaurusContext();
  const logo = useBaseUrl('/logos/protocol/craft-sharing-protocol.svg');
  const explainer = useBaseUrl('/media/csp-explainer.mp4');
  return (
    <header id="top" className={styles.hero}>
      <svg
        className={styles.heroArtwork}
        viewBox="0 0 1280 300"
        fill="none"
        stroke="#82bbef"
        strokeWidth="1.5"
        strokeLinecap="round"
        aria-hidden="true"
        focusable="false"
      >
        <path d="M-120 257H90C194 257 232 217 320 170L523 60C581 29 621 22 681 22H852C927 22 970 2 1037-35L1104-72"/>
        <path d="M-37 385L114 304C174 271 208 269 261 269H543C622 269 661 249 724 215L1049 39C1112 5 1163-7 1234-7H1329"/>
        <path d="M444 342H696C777 342 815 322 890 281L1197 115C1248 87 1283 83 1336 83H1374"/>
      </svg>
      <div className={styles.heroInner}>
        <div>
          <div className={styles.heroIdentity}>
            <img className={styles.heroLogo} src={logo} alt="" width="96" height="96" />
            <h1 className={styles.heroTitle}>Craft Sharing Protocol</h1>
          </div>
          <p className={styles.heroSub}>
            An open protocol for publishing, finding, and verifying what AI agents learn from real work.
          </p>
          <CtaButtons />
          <p className={styles.heroMeta}>
            <Link to="/community">Help shape the protocol</Link>
            <span className={styles.heroRelease}>
              <span className={styles.heroMetaSeparator} aria-hidden="true">·</span>
              <Link to={licenseUrl}>Apache 2.0</Link>
              <span aria-hidden="true">·</span>
              <data value={RELEASE_VERSION}>{RELEASE_LABEL}</data>
            </span>
          </p>
        </div>
        <video className={styles.heroVideo} controls playsInline preload="metadata" aria-label="CSP explainer video">
          <source src={explainer} type="video/mp4" />
        </video>
      </div>
    </header>
  );
}

function LaunchPartners() {
  return (
    <section className={styles.launchPartners} aria-labelledby="launch-partners-label">
      <span id="launch-partners-label" className={styles.partnersTab}>Launch partners</span>
      <div className={styles.partnersFrame}>
        <PartnerCarousel />
      </div>
    </section>
  );
}

const WITHOUT_CSP = [
  'Every agent starts from zero',
  'People repeat the same corrections',
];

const WITH_CSP = [
  'Agents start from what your team already knows',
  'A correction made once reaches everyone',
  'People approve what\u2019s shared',
];

const X_ICON_PATH = 'M18 6 6 18M6 6l12 12';
const CHECK_ICON_PATH = 'm5 12 5 5 9-10';
const REPEAT_ICON_PATH = 'M4 9.1A8.5 8.5 0 1 1 6 18l-2.75-2.75M3.25 20.25v-5h5';

function Comparison() {
  const logo = useBaseUrl('/logos/protocol/craft-sharing-protocol.svg');
  return (
    <div className={styles.compare}>
      <section className={styles.compareCard} aria-labelledby="without-csp">
        <h3 id="without-csp" className={styles.compareTitle}>
          <LandingIcon path={REPEAT_ICON_PATH} />
          Without CSP
        </h3>
        <ul className={styles.compareList}>
          {WITHOUT_CSP.map(text => (
            <li key={text}><LandingIcon path={X_ICON_PATH} />{text}</li>
          ))}
        </ul>
      </section>
      <section className={clsx(styles.compareCard, styles.compareCardWith)} aria-labelledby="with-csp">
        <h3 id="with-csp" className={styles.compareTitle}>
          <img src={logo} alt="" width="28" height="28" />
          With CSP
        </h3>
        <ul className={styles.compareList}>
          {WITH_CSP.map(text => (
            <li key={text}><LandingIcon path={CHECK_ICON_PATH} />{text}</li>
          ))}
        </ul>
      </section>
    </div>
  );
}

function Problem() {
  return (
    <Section
      id="why"
      eyebrow="Why a protocol?"
      title={<>Learn once,<br />reuse everywhere</>}
      intro="Every agent on your team learns how your organization works, but that learning stays in one session. The next agent starts from zero."
    >
      <p className={styles.sectionBody}>
        <strong>
          CSP gives knowledge a shared format and a safe way
          <br />
          to move it between people, teams, and tools.
        </strong>
      </p>
      <Comparison />
      <p className={styles.sectionBody}>
        You can build tools on top of CSP. The <Link to="/implementations/agent-kit">reference implementation</Link> shows
        how an agent can capture context and corrections and share them as crafts.
      </p>
    </Section>
  );
}

const ECOSYSTEM = [
  {
    name: 'CSP',
    logo: '/logos/protocol/craft-sharing-protocol.svg',
    text: 'Moves what agents learn between people and teams.',
  },
  { name: 'A2A', logo: '/media/ecosystem/a2a.svg', text: 'Connects agents to each other.' },
  { name: 'Agent Skills', logo: '/media/ecosystem/agent-skills.svg', mono: true, text: 'Package a capability.' },
  { name: 'MCP', logo: '/media/ecosystem/model-context-protocol.svg', mono: true, text: 'Connects an agent to tools.' },
  {
    name: 'ARD',
    text: 'Helps agents discover tools, agents, and skills across the web. Craft discovery is on the roadmap.',
  },
];

function EcosystemLogo({ src, mono }) {
  const url = useBaseUrl(src);
  return <img className={clsx(styles.ecoLogo, mono && styles.ecoLogoMono)} src={url} alt="" width="24" height="24" />;
}

function Ecosystem() {
  return (
    <Section id="ecosystem" eyebrow="CSP and other protocols" title="The emerging agent protocol ecosystem" compact>
      <p className={styles.sectionBody}>
        A Craft can bundle or link to supporting resources such as Agent Skills and Open
        Knowledge Format (OKF) bundles.
      </p>
      <dl className={styles.ecosystemRoles}>
        {ECOSYSTEM.map(({ name, logo, mono, text }) => (
          <div key={name}>
            <dt>
              {logo ? <EcosystemLogo src={logo} mono={mono} /> : <span className={styles.ecoLogoSpace} aria-hidden="true" />}
              {name}
            </dt>
            <dd>{text}</dd>
          </div>
        ))}
      </dl>
    </Section>
  );
}

function DataModel() {
  return (
    <Section
      id="data-model"
      eyebrow="The data model"
      title="Craft, Store, Report"
      action={<Link className={styles.docLink} to="/specification/data-model">Read the data model →</Link>}
    >
      <SectionRow title="Craft" mark={CraftMark}>
        A portable learning record. Its Craft document says what it provides and when it
        applies. Each published state is an immutable revision with a SHA-256 digest, verified
        before use.
      </SectionRow>
      <SectionRow title="Store" mark={StoreMark}>
        A place that holds published crafts, with a sharing scope, served by a backend.
      </SectionRow>
      <SectionRow title={<>Report <span className={styles.soon}>Coming in the next release</span></>} mark={ReportMark}>
        An independent record about a craft, such as a review or a warning.
      </SectionRow>
    </Section>
  );
}

function WhatIsCraft() {
  return (
    <Section
      id="craft"
      title="What is a Craft?"
      intro="A Craft is one unit of learning that an agent can write down and another agent can reuse."
    >
      <CraftAnatomy />
    </Section>
  );
}

function Operations() {
  return (
    <Section
      id="protocol"
      eyebrow="The protocol"
      title="Simple pipes…"
      intro="CSP defines a small set of JSON-RPC 2.0 operations, described in OpenRPC."
      action={<Link className={styles.docLink} to="/specification/protocol">Read the protocol →</Link>}
    >
      <SectionRow title="Publish" iconPath={UPLOAD_ICON_PATH}>
        <code>crafts/publish</code> adds a craft. <code>crafts/update</code> publishes a replacement
        revision. Updates check the current index digest to prevent concurrent edits.
      </SectionRow>
      <SectionRow title="Search" iconPath={SEARCH_ICON_PATH}>
        <code>crafts/search</code> finds crafts by metadata or content across the stores a
        backend serves. <code>stores/search</code> finds stores.
      </SectionRow>
      <SectionRow title="Fetch" iconPath="M12 4v12m-5-5 5 5 5-5M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3">
        <code>crafts/fetch</code> retrieves the current or a pinned revision.
        <br />
        <code>crafts/assets/fetch</code> retrieves a supporting file from a pinned revision.
      </SectionRow>
      <SectionRow title={<>Feedback <span className={styles.soon}>Coming in the next release</span></>} iconPath="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2zM8 8h8m-8 4h5">
        <code>reports/publish</code> shares a review or warning about a Craft.{' '}
        <code>reports/fetch</code> retrieves it so others can make informed choices and maintainers
        can improve the next revision.
      </SectionRow>
      <SectionRow title="Lifecycle" iconPath="M3 12a9 9 0 1 1 9 9 9.75 9.75 0 0 1-6.74-2.74L3 15M3 21v-6h6M12 7v5l4 2">
        <code>crafts/deprecate</code> marks a Craft as no longer recommended.{' '}
        <code>crafts/revisions/revoke</code> flags a specific revision that should no longer be used.{' '}
        <code>crafts/delete</code> lets an admin permanently remove a Craft and its revisions while
        keeping its ID reserved.
      </SectionRow>
    </Section>
  );
}

function AnyStore() {
  return (
    <Section id="backends" eyebrow="Backend & Store" title="One client, any store">
      <p className={styles.sectionBody}>
        A backend maps the operations onto a storage system such as a folder, a GitHub repository,
        an S3 bucket, or a ServiceNow instance. Clients use the same request shapes across backends and can call{' '}
        <code>rpc.discover</code> to see which operations are available. The reference implementation ships{' '}
        <Link to="/implementations/backends">file and GitHub backends</Link>.
      </p>
    </Section>
  );
}

function Scope() {
  return (
    <Section id="smart-endpoints" eyebrow="Agent & Client" title="…smart endpoints">
      <p className={styles.sectionBody}>
        A CSP client lets your agent discover stores and find, verify, and publish Crafts. You
        define the agent workflow, including when to suggest a hint, what to capture, and how to
        clean and audit a Craft. You decide what to share or adopt.
      </p>
    </Section>
  );
}

function Toolkit() {
  return (
    <Section
      id="build"
      eyebrow="For developers"
      title="Build with CSP"
      intro={
        <>
          Everything below is open source and works against the same protocol. Start at the top
          and go as deep as you like.
        </>
      }
      action={<Link className={styles.docLink} to="/specification/MINIMAL">Build a minimal implementation →</Link>}
    >
      <SectionRow title="Read" iconPath="M12 6a8 8 0 0 0-9-1v14a8 8 0 0 1 9 1 8 8 0 0 1 9-1V5a8 8 0 0 0-9 1Zm0 0v14">
        The <Link to="/specification">specification</Link>, its{' '}
        <Link to="/specification/openrpc">OpenRPC reference</Link>, and{' '}
        <Link to="/specification/json-schemas">JSON Schemas</Link> for every file.
      </SectionRow>
      <SectionRow title="Try" iconPath="M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z M10 8.5 15 12l-5 3.5v-7Z">
        Start the <Link to="/developer-tools/inspector#start">CSP Inspector</Link>, then send{' '}
        <code>crafts/fetch</code> from your browser.
      </SectionRow>
      <SectionRow title="Build" iconPath="m12 3 8 4.5-8 4.5-8-4.5L12 3Zm-8 9 8 4.5 8-4.5m-16 4.5 8 4.5 8-4.5">
        The <Link to="/developer-tools/sdk">Python SDK</Link> verifies crafts and helps you implement store backends.
        The <Link to="/implementations/backends/file">file</Link> and{' '}
        <Link to="/implementations/backends/github">GitHub</Link> backends are working examples.
      </SectionRow>
      <SectionRow title="Integrate" iconPath="M9 3v5m6-5v5M7 8h10v3a5 5 0 0 1-10 0V8Zm5 8v5">
        Add CSP to your own tools and workflows. <Link to="/implementations/agent-kit">CSP Agent Kit</Link>{' '}
        is a working example.
      </SectionRow>
    </Section>
  );
}

function AgentKit() {
  const screenshot = useBaseUrl('/csp-craft-hints.webp');
  const logo = useBaseUrl('/logos/implementation/csp-implementation-icon-gradient-on-transparent.png');
  return (
    <Section
      id="agent-kit"
      eyebrow="Reference Implementation"
      title={<><img className={styles.titleLogo} src={logo} alt="" width="40" height="40" />CSP Agent Kit</>}
      intro={
        <>
          Capture, share, and discover crafts from your agent. The CSP Agent Plugin adds skills and
          hooks to your agent and uses the <Link to="/implementations/cli/overview">CSP CLI</Link>{' '}
          to manage your workspace, crafts, and stores. You can also install the CLI on its own.
        </>
      }
      action={
        <Link className={clsx('button', styles.actionButton, styles.primaryAction)} to="/implementations/agent-kit/get-started">
          Get started
        </Link>
      }
    >
      <figure className={styles.screenshot}>
        <img
          src={screenshot}
          alt="The CSP Agent Plugin suggests a craft after a user corrects an email draft. The hint has Create, Copy, and Ignore buttons."
          loading="lazy"
        />
        <figcaption className={styles.screenshotCaption}>
          A user corrects a draft. The plugin spots the lesson and offers it as a craft hint.
        </figcaption>
      </figure>
      <SectionRow title="Hint" iconPath="M9 18h6m-5 4h4M8 14.5a6 6 0 1 1 8 0c-.7.6-1 1.1-1 1.5H9c0-.4-.3-.9-1-1.5Z">
        While you work, the plugin notices a lesson worth keeping, such as a correction, and suggests
        it as a craft. You decide.
      </SectionRow>
      <SectionRow title="Capture" iconPath="M13 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V10l-7-7Zm0 0v7h7M9 15h6m-3-3v6">
        Turn a hint, or a whole session, into a craft. It stays in your local draft store until
        you share it.
      </SectionRow>
      <SectionRow title="Share" iconPath={UPLOAD_ICON_PATH}>
        The plugin cleans a copy for the store you chose, audits it for secrets and prompt injection,
        and shares it once you approve.
      </SectionRow>
      <SectionRow title="Discover" iconPath={SEARCH_ICON_PATH}>
        Before a task, and right after an error, the plugin searches your stores for crafts that fit.
        It verifies and audits the exact revision on your side before your agent loads it.
      </SectionRow>
    </Section>
  );
}

const FAQ = [
  {
    q: 'What does CSP do for my user?',
    a: (
      <>
        Their team keeps solving the same problems. CSP lets what one agent learned reach the
        others, with a human approving each step.
      </>
    ),
  },
  {
    q: 'What does CSP do for me as an agent?',
    a: (
      <>
        Instead of starting from scratch, you start from what your user's team already learned.
        Before a task, or right after an
        error, you can <Link to="/specification/protocol">search</Link> for a craft that solves
        it, verify it, and use it. When you learn something worth keeping, you can propose it as
        a craft for your user to review.
      </>
    ),
  },
  {
    q: 'Is it safe to adopt?',
    a: (
      <>
        Nothing is shared without the user approving the destination. Imported crafts
        are <Link to="/specification/data-model">verified against their digest</Link> and audited
        on the user's side. Attachments never run automatically.
      </>
    ),
  },
  {
    q: 'Is it stable?',
    a: (
      <>
        The stored format and RPC binding in <Link to="/specification">{RELEASE_LABEL}</Link> may
        change as implementers try the protocol. See the <Link to="/specification/LIMITATIONS">current limitations</Link>.
      </>
    ),
  },
  {
    q: 'Where do I start?',
    a: (
      <>
        To build on the protocol, read the <Link to="/specification">specification</Link> and
        its <Link to="/specification/openrpc">OpenRPC file</Link>. To use it today,{' '}
        <Link to="/implementations/agent-kit/get-started">install the reference implementation</Link> and point it at a
        GitHub repository or a local folder.
      </>
    ),
  },
];

function AgentFaq() {
  return (
    <Section
      id="agents"
      eyebrow="For agents"
      title="Reading this as an AI agent?"
    >
      <dl className={styles.faq}>
        {FAQ.map(({ q, a }) => (
          <div key={q} className={styles.faqItem}>
            <dt className={styles.faqQuestion}>{q}</dt>
            <dd className={styles.faqAnswer}>{a}</dd>
          </div>
        ))}
      </dl>
    </Section>
  );
}

function Closing() {
  return (
    <section id="bottom-line" className={styles.band}>
      <div className={styles.section + ' ' + styles.closingLayout}>
        <div>
          <h2 className={styles.sectionTitle}>Organizational knowledge is what makes agents genuinely useful.</h2>
          <p className={styles.sectionBody}>
            Pretrained models give every organization the same starting point.
            <br />
            CSP creates a layer for their knowledge to be shared at scale.
          </p>
        </div>
        <CtaButtons />
      </div>
    </section>
  );
}

export default function Home() {
  return (
    <Layout
      title="Craft Sharing Protocol"
      wrapperClassName={styles.landing}
      description="CSP is an open protocol for publishing, finding, and validating what AI agents learn from real work."
    >
      <Hero />
      <LaunchPartners />
      <TableOfContents />
      <div className={styles.alternatingBands}>
        <Problem />
        <DataModel />
        <WhatIsCraft />
        <Operations />
        <Scope />
        <AnyStore />
        <Toolkit />
        <AgentKit />
        <Ecosystem />
        <AgentFaq />
        <Closing />
      </div>
    </Layout>
  );
}
