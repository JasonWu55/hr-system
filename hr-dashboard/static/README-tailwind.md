# Regenerating tailwind.css

`tailwind.css` is a prebuilt, committed stylesheet. It replaced the Tailwind Play
CDN (`cdn.tailwindcss.com`), whose in-browser compiler recompiled on every Alpine
DOM mutation and froze the tab.

After adding/removing utility classes in `templates/` or `static/*.js`, rebuild:

```sh
cd hr-dashboard
npx -y tailwindcss@3 -c tailwind.config.js -i tailwind.input.css -o static/tailwind.css --minify
```

Config (content globs + custom colors/fonts) lives in `tailwind.config.js`;
`tailwind.input.css` is just the three `@tailwind` directives.
