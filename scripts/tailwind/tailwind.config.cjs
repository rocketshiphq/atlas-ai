// Include the HTML shell, inline Python-rendered pages, and dynamic UI classes
// (whose complete utility names are present in the JavaScript sources).
module.exports = {
    content: ['./templates/**/*.html', './app_simple.py', './static/**/*.js'],
};
