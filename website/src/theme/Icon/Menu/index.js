import React from 'react';

export default function IconMenu({width = 20, height = 20, ...props}) {
  return (
    <svg width={width} height={height} viewBox="0 0 20 20" aria-hidden="true" {...props}>
      <path d="M3 4h14 M3 10h14 M3 16h14" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  );
}
