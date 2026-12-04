const { baseURL } = require('./api.json')

exports.listProducts = () => wx.request({ url: baseURL + '/products' })
