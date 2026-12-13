// @ts-check
import { defineConfig } from 'astro/config';
import react from '@astrojs/react';
import {explorerBrowseAssets} from './scripts/explorer-browse-assets.mjs';

const docsProxyPrefix = '/congressional-tech/_document-search';
const docsProxyOrigin = process.env.ARCHIVE_DOCS_PROXY_ORIGIN;
const docsProxy = docsProxyOrigin ? {
  [`^${docsProxyPrefix}/v1/(search|section)(\\?|$)`]: {
    target: docsProxyOrigin,
    changeOrigin: true,
    rewrite: (path) => path.slice(docsProxyPrefix.length),
    configure: (proxy) => proxy.on('proxyReq', (request) => {
      request.removeHeader('origin');
      request.removeHeader('cookie');
      request.removeHeader('authorization');
    }),
  },
} : undefined;

// Static Astro site for the congressional-tech initiative, deployed to
// GitHub Pages at https://civictechdc.github.io/congressional-tech/.
// React islands provide the Committee Explorer and the original YouTube report.
export default defineConfig({
  site: 'https://civictechdc.github.io',
  base: '/congressional-tech',
  output: 'static',
  vite: {server: {proxy: docsProxy}, preview: {proxy: docsProxy}},
  integrations: [react(), await explorerBrowseAssets(process.env.EXPLORER_BROWSE_DIR)],
});
