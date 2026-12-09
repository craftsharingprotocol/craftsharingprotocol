import React from 'react';
import Link from '@docusaurus/Link';
import styles from './ActionButton.module.css';

export default function ActionButton({to, children}) {
  return <Link className={`button button--lg ${styles.button}`} to={to}>{children}</Link>;
}
