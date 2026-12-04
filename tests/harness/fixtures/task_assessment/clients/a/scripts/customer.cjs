const { writeFileSync } = require('node:fs')

writeFileSync('customer/api.json', JSON.stringify({ baseURL: 'http://127.0.0.1:8080' }))
