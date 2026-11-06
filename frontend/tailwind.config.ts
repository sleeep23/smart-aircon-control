import type { Config } from 'tailwindcss'
import animate from 'tailwindcss-animate'
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: { extend: {
    colors: Object.fromEntries(['border','input','ring','background','foreground','primary','secondary','destructive','muted','accent','popover','card'].map(key=>[key, key==='border'||key==='input'||key==='ring'||key==='background'||key==='foreground'?`hsl(var(--${key}))`:{DEFAULT:`hsl(var(--${key}))`,foreground:`hsl(var(--${key}-foreground))`} ])),
    borderRadius: {lg:'var(--radius)',md:'calc(var(--radius) - 2px)',sm:'calc(var(--radius) - 4px)'}
  } }, plugins: [animate],
} satisfies Config
