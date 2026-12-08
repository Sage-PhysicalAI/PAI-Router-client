import React from 'react';
import OriginalDocRootLayout from '@theme-original/DocRoot/Layout';
import type {Props} from '@theme/DocRoot/Layout';

export default function DocRootLayout(props: Props) {
  return <div className="maas-docs-layout"><OriginalDocRootLayout {...props}/></div>;
}
