import React from 'react';
import clsx from 'clsx';
import Layout from '@theme/Layout';
import Link from '@docusaurus/Link';
import useBaseUrl from '@docusaurus/useBaseUrl';
import {discordUrl, repositoryUrl} from '@site/site_links.json';
import PartnerCarousel, { PARTNERS } from '../components/PartnerCarousel';
import styles from './community.module.css';

const CARDS = [
  {
    title: 'Report an issue',
    iconPath: 'M8 2l1.9 1.9M16 2l-1.9 1.9M9 7.1V6a3 3 0 0 1 6 0v1.1M12 20a6 6 0 0 1-6-6v-3a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v3a6 6 0 0 1-6 6Zm0 0v-9M6.5 13H2m4-5L3 6m15 7h4m-4-5 3-2M6 17l-3 2m15-2 3 2',
    description: 'Found a bug, a confusing doc, or a gap in the spec? Open an issue so the team can track it.',
    action: 'Browse issues',
    to: repositoryUrl + '/issues',
  },
  {
    title: 'Join the Discord',
    iconPath: 'M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2zM8 10h.01M12 10h.01M16 10h.01',
    description: 'Ask questions, share what you’re building, and talk with the people working on CSP.',
    action: 'Join the Discord',
    to: discordUrl,
  },
  {
    title: 'Contribute on GitHub',
    iconPath: 'm16 18 6-6-6-6M8 6l-6 6 6 6',
    description: 'Browse the source, pick up an open issue, or send a pull request to the specification, developer tools, or implementations.',
    action: 'View the repository',
    to: repositoryUrl,
  },
];

const FEATURED_QUOTE = {
  company: 'ServiceNow',
  logo: 'servicenow',
  name: 'Miku Jha',
  role: 'Group Vice President of Applied AI Research and Forward Deployed Engineering',
  text: 'Every enterprise can use the same models. What differentiates them is what its people know. Today, this know-how is provided to an AI agent once, in passing, and then it’s gone when the session ends. The Craft Sharing Protocol keeps this know-how in the enterprise’s hands, so the whole organization gets better each time one person solves a hard challenge. This is the foundation for a self-learning organization. Rent the model. Own the continuous learning loop.',
};

const QUOTES = [
  {
    company: 'Google Cloud',
    logo: 'google',
    name: 'Rao Surapaneni',
    role: 'Vice President and General Manager, Business Applications Platform',
    text: 'Agent interactions generate valuable knowledge that enterprises can’t afford to lose. Craft Sharing Protocol (CSP) offers a practical, human-in-the-loop approach to capturing, sharing, and continuously improving those lessons across teams and workflows. We look forward to working with ServiceNow and the community to connect CSP with open standards like Agentic Resource Discovery (ARD) for trusted discovery and Open Knowledge Format (OKF) for portable bundles—helping make enterprise agents more reliable, capable, and portable across models, harnesses, and platforms.',
  },
  {
    company: 'Accenture',
    logo: 'accenture',
    name: 'Ram Ramalingam',
    role: 'FDE and Software and Platform Engineering Lead',
    text: 'In engineering AI for our clients, we focus on turning field experience into knowledge that can be reused and scaled across any AI model. Approaches that allow people and agents across the organization to build on that expertise, with humans in control throughout, are the kind of foundation enterprise AI needs more of for success at scale.',
  },
  {
    company: 'Replit',
    logo: 'replit',
    name: 'Vatsal Mehta',
    role: 'Head of FDE',
    text: 'In forward deployed work, the most useful knowledge is not always written down: why a fix worked, and where it would fail. An engineer explains that to one agent, once, and it is gone when the session ends. Craft Sharing Protocol (CSP) standardizes how that ‘craft’ is stored and shared, under the engineer’s name. We need that to help every company become self-driven.',
  },
  {
    company: 'Refold',
    logo: 'refold',
    name: 'Jugal Anchalia',
    role: 'Co-founder & CEO',
    text: 'Every enterprise has that one person who knows why the ERP is set up the way it is. Our agents build integrations and get better the moment that person talks. Craft Sharing Protocol keeps what they said around for every other agent, with a human approving it. Glad it’s open since nobody runs on one vendor. We’re in.',
  },
  {
    company: 'ClickHouse',
    logo: 'clickhouse',
    name: 'Ryadh Dahimene',
    role: 'Director of Product Management AI/ML',
    text: 'ClickHouse is an open platform for AI, where agents are a first-class user persona. It’s exciting to see new initiatives around maintaining the context layer for agents. What teams and their agents learn on the job should be reusable and maintainable, in stores customers own, in open formats, approved by users.',
  },
  {
    company: 'SiftHub',
    logo: 'sifthub',
    name: 'Manisha Raisinghani',
    role: 'Founder and CEO',
    text: 'Wealth compounds. So does context, but only for the person who holds it. Take sales: recordings show what the solutions engineer or domain expert said to win, never why, or when to say the opposite. That judgment takes years to build and stays single player. Craft Sharing Protocol makes it multiplayer, so every rep and agent inherits it as they work.',
  },
  {
    company: 'Sprinto',
    logo: 'sprinto',
    name: 'Girish Redekar',
    role: 'Cofounder & CEO',
    text: 'Sprinto’s business is proving that governance and compliance work in practice. That requires knowing how and why a decision was made, not just its outcome. Craft Sharing Protocol offers an open way to carry that judgment across teams and AI tools, with people in control. We see real promise in making expertise reusable without losing accountability.',
  },
  {
    company: 'Foundation AI',
    logo: 'foundation-ai',
    name: 'Inbal Budowski-Tal',
    role: 'VP of AI',
    text: 'Law firms engage Foundation AI to identify, implement, and refine their document operations and workflows. The Craft Sharing Protocol keeps that work current, capturing each new practice their attorneys develop and sharing it across the firm. We are pleased to collaborate with ServiceNow Research in support of that goal.',
  },
  {
    company: 'WRITER',
    logo: 'writer',
    name: 'Waseem Alshikh',
    role: 'CTO and Co-Founder',
    text: 'Enterprise context is a problem we’ve been working on for years — making what people teach their AI reusable across the organization. Craft Sharing Protocol is an open step the ecosystem has needed, and we’re glad to help shape it.',
  },
  {
    company: 'Chargebee',
    logo: 'chargebee',
    name: 'Rajaraman Santhanam',
    role: 'Co-founder and Chief Product Officer',
    text: 'The Craft Sharing Protocol has the potential to turn human expertise and operational learnings into reusable organizational knowledge across agents, workflows, and systems. This aligns well with our vision for Arc, Chargebee’s agent-native platform for finance and revenue operations, where human-agent collaboration and continuous learning are central to how work gets done.',
  },
  {
    company: 'EY',
    logo: 'ey',
    name: 'Michael Flynn',
    role: 'US Technology Sector Consulting Leader',
    text: 'Super Intelligence delivers its greatest enterprise value when knowledge gained through everyday work becomes an enduring, reusable asset. The Craft Sharing Protocol (CSP) offers a powerful way to make that knowledge portable across people and AI agents. We’re proud to join ServiceNow and the broader open-source community in advancing CSP and unlocking its potential for businesses.',
  },
  {
    company: 'Corelight',
    logo: 'corelight',
    name: 'Brian Dye',
    role: 'CEO',
    text: 'In security, context from previous investigations helps teams connect evidence and respond faster. At Corelight, we see Craft Sharing Protocol supporting our internal tools and agentic product capabilities. Its open source approach can help enable interoperability across agent ecosystems, extending the role of open source in turning individual insights into shared intelligence.',
  },
  {
    company: 'Evalueserve',
    logo: 'evalueserve',
    name: 'Pallab Deb',
    role: 'CEO',
    text: 'An enterprise’s domain knowledge and understanding of how work actually gets done are among its most valuable assets. The opportunity is to make that knowledge reusable and scalable across people, workflows and AI agents. Our deep domain expertise across financial services, manufacturing and consumer goods, and pharma and life sciences gives us a strong foundation to put this into practice. We’re excited to be a launch partner for ServiceNow’s Craft Sharing Protocol and help shape what comes next.',
  },
  {
    company: 'Torq',
    logo: 'torq',
    name: 'Leonid Belkind',
    role: 'CTO and Co-Founder',
    text: 'Torq is proud to join ServiceNow as a founding partner in the launch of the Craft Sharing Protocol, an important initiative that will help define how enterprises harness the full potential of agentic AI. Real enterprise adoption of AI agents depends on contextual inference: the ability to interpret data, understand actions, and make decisions specific to the environments in which they operate. At Torq, we’re already bringing this vision to life through the Torq AI SOC Platform, where autonomous agents continuously learn from human expertise, institutional knowledge, and real-world outcomes. By collaborating with ServiceNow to advance open standards for enterprise AI, we’re helping establish the foundation for more intelligent, adaptive, and effective autonomous operations across the enterprise.',
  },
];

function QuoteCard({ quote: { company, logo, name, role, text }, reverse }) {
  const logoBase = useBaseUrl('/logos/partners/');
  return (
    <figure className={clsx(styles.quote, reverse && styles.quoteReverse)}>
      <div className={styles.quoteLogo}>
        <img src={`${logoBase}${logo}.png`} alt={company} loading="lazy" />
      </div>
      <div className={styles.quoteBody}>
        <blockquote>
          <p>{text}</p>
        </blockquote>
        <figcaption>
          <strong>{name}</strong>, {role}, {company}
        </figcaption>
      </div>
    </figure>
  );
}

function Quotes() {
  return (
    <>
      <div className={styles.featuredQuote}>
        <QuoteCard quote={FEATURED_QUOTE} />
      </div>
      <section className={styles.quotes} aria-labelledby="partner-quotes">
        <h2 id="partner-quotes" className={styles.quotesTitle}>What launch partners say</h2>
        {QUOTES.map((quote, index) => (
          <QuoteCard key={quote.company} quote={quote} reverse={index % 2 === 1} />
        ))}
      </section>
    </>
  );
}

const PARTNER_NAMES = PARTNERS.map(([name]) => name).sort((a, b) => a.localeCompare(b));

export default function Community() {
  return (
    <Layout
      title="Community"
      description="Report issues, join the community, and help build the Craft Sharing Protocol."
    >
      <main className={styles.page}>
        <h1 className={styles.title}>Community</h1>
        <p className={styles.lede}>
          CSP is open source (Apache 2.0) and still being shaped.
          <br />
          Talk with the community, help build, or report what&rsquo;s broken.
        </p>
        <ul className={styles.cards}>
          {CARDS.map(({ title, iconPath, description, action, to }) => (
            <li key={title} className={styles.card}>
              <div className={styles.cardHeader}>
                <span className={styles.icon} aria-hidden="true">
                  <svg
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.7"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    focusable="false"
                  >
                    <path d={iconPath} />
                  </svg>
                </span>
                <h2 className={styles.cardTitle}>{title}</h2>
              </div>
              <p className={styles.cardBody}>{description}</p>
              <Link className={styles.cardButton} to={to}>{action}</Link>
            </li>
          ))}
        </ul>
        <div className={styles.partnersWrap}>
          <span className={styles.partnersTab} aria-hidden="true">Launch partners</span>
          <div className={styles.partners}>
            <PartnerCarousel />
          </div>
        </div>
        <Quotes />
        <section className={styles.partnerList} aria-labelledby="all-partners">
          <h2 id="all-partners" className={styles.quotesTitle}>Launch Partners</h2>
          <p>ServiceNow is the founding organization.</p>
          <ul>
            {PARTNER_NAMES.map(name => <li key={name}>{name}</li>)}
          </ul>
        </section>
      </main>
    </Layout>
  );
}
