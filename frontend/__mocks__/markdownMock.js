const fs = require('fs');

module.exports = {
  process(_src, filename) {
    const text = fs.readFileSync(filename, 'utf8');
    return { code: `module.exports = ${JSON.stringify(text)};` };
  },
};
