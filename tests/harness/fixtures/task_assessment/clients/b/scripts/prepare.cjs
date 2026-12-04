const { writeFileSync } = require('node:fs')

const client = process.argv[2]
if (!['customer', 'staff'].includes(client)) throw new Error('unknown client')
writeFileSync(client + '/api.json', JSON.stringify({ baseURL: 'http://127.0.0.1:8080' }))
