const fs = require('node:fs');
const out = '../apps/core/static/core/vendor';
fs.mkdirSync(out, {recursive: true});
for (const [source, target] of [
    ['lucide/dist/umd/lucide.min.js', 'lucide.min.js'],
    ['lucide/LICENSE', 'lucide.LICENSE'],
    ['tailwindcss/LICENSE', 'tailwindcss.LICENSE'],
]) {
    fs.copyFileSync('node_modules/' + source, out + '/' + target);
}
