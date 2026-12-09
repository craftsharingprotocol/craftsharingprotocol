import React from 'react';
import useBaseUrl from '@docusaurus/useBaseUrl';
import styles from './DemoVideo.module.css';

export default function DemoVideo() {
  const src = useBaseUrl('/media/csp-demo.mp4');
  return (
    <video className={styles.video} controls preload="metadata" playsInline>
      <source src={src} type="video/mp4" />
      Your browser does not support embedded video. <a href={src}>Download the demo</a>.
    </video>
  );
}
