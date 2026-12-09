import React from 'react';
import {translate} from '@docusaurus/Translate';
import styles from './styles.module.css';

export default function IconExternalLink({width = 14, height = 14}) {
  return (
    <svg
      width={width}
      height={height}
      viewBox="0 0 16 16"
      role="img"
      aria-label={translate({
        id: 'theme.IconExternalLink.ariaLabel',
        message: '(opens in new tab)',
        description: 'The ARIA label for the external link icon',
      })}
      className={styles.icon}>
      <path
        d="M4 12 12 4 M6 4h6v6"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
