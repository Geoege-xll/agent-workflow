const { baseURL } = require('./api.json')

exports.listOrders = () => wx.request({ url: baseURL + '/orders' })
