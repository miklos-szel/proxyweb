// Copy the locked distributions and their license notices for offline deployment.
import {mkdirSync, copyFileSync, readdirSync} from 'node:fs';
import {dirname} from 'node:path';

const assets = {
    'bootstrap': ['dist/css/bootstrap.min.css', 'dist/js/bootstrap.bundle.min.js'],
    'jquery': ['dist/jquery.min.js'],
    'datatables.net': ['js/jquery.dataTables.min.js'],
    'datatables.net-bs5': ['js/dataTables.bootstrap5.min.js', 'css/dataTables.bootstrap5.min.css'],
    'codemirror': ['lib/codemirror.js', 'lib/codemirror.css', 'mode/sql/sql.js', 'theme/material-darker.css'],
    'sql-formatter': ['dist/sql-formatter.min.js'],
    '@fortawesome/fontawesome-free': ['css/all.min.css', 'webfonts/fa-solid-900.woff2',
        'webfonts/fa-regular-400.woff2', 'webfonts/fa-brands-400.woff2'],
    // index.css plus every subset it references (the UI font, formerly Google Fonts)
    '@fontsource-variable/inter': ['index.css', ...['cyrillic-ext', 'cyrillic', 'greek-ext', 'greek',
        'vietnamese', 'latin-ext', 'latin'].map(subset => `files/inter-${subset}-wght-normal.woff2`)]
};
for (const [pkg, files] of Object.entries(assets)) {
    const src = 'node_modules/' + pkg;
    const license = readdirSync(src).find(file => /^license(\.txt)?$/i.test(file));
    if (!license) throw Error('License missing for ' + pkg);
    for (const file of [...files, license]) {
        const dest = 'static/vendor/' + pkg + '/' + file;
        mkdirSync(dirname(dest), {recursive: true});
        copyFileSync(src + '/' + file, dest);
    }
}
