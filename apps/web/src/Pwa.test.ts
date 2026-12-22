import { describe, expect, it } from 'vitest';
import manifestText from '../public/manifest.webmanifest?raw';
import worker from '../public/sw.js?raw';
import indexHtml from '../index.html?raw';
import main from './main.tsx?raw';

describe('PWA shell', () => {
  it('provides a linked manifest with standalone display and an icon', () => {
    const manifest = JSON.parse(manifestText);
    expect(manifest.name).toBe('CEO Agent 控制台');
    expect(manifest.display).toBe('standalone');
    expect(manifest.icons.length).toBeGreaterThan(0);
    expect(indexHtml).toContain('rel="manifest"');
  });

  it('registers a service worker that never caches business API responses', () => {
    expect(main).toContain("navigator.serviceWorker.register('/sw.js')");
    expect(worker).toContain("url.pathname.startsWith('/api/')");
    expect(worker).toContain("event.respondWith(fetch(request))");
  });
});
