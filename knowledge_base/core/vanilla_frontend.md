---
title: HTML, CSS and vanilla JavaScript frontends
source: https://developer.mozilla.org/
tags: html, css, javascript, frontend, fetch, responsive, accessibility
---
# Structure without frameworks
A multi-page vanilla frontend uses one HTML file per page, shared CSS files (variables, components, layout) and small JavaScript modules per page plus one shared API helper. No build step is required, so files can be served directly by the backend.

# Calling a JSON API
Use `fetch(url, {method, headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)})`. Check `response.ok` before parsing, and show a user-facing error when a request fails. Store a bearer token in memory or `localStorage` and send it in the `Authorization` header.

# Safe rendering
Insert user-provided text with `textContent` or escape it before using `innerHTML`, to prevent cross-site scripting. Never build HTML from unescaped API data.

# Responsive layout
CSS Grid and Flexbox handle most layouts. Use custom properties (`--primary`) for the colour system, `rem` units for typography and media queries such as `@media (max-width: 768px)` to adapt navigation and grids for small screens.

# Accessibility
Use semantic elements (`header`, `nav`, `main`, `button`, `label`), associate every input with a label, keep visible focus styles and ensure text contrast of at least 4.5:1.
