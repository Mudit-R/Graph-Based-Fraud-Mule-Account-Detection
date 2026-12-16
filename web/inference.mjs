// Browser equivalent of TemporalPaymentGNN and LivePaymentIntake. Times are
// hour buckets. Only earlier buckets can influence a payment's features.
const sigmoid = x => 1 / (1 + Math.exp(-x));
const silu = x => x * sigmoid(x);
const dot = (a, b) => a.reduce((sum, v, i) => sum + v * b[i], 0);

export function evaluate(model, target, history) {
  const {width, heads, weights, scale, center, window, neighbors, kinds, lookbacks} = model;
  const extent = width / heads;
  function linear(name, input) {
    return weights[name + '.weight'].map((row, i) => dot(row, input) + weights[name + '.bias'][i]);
  }
  function encode(event) {
    const {amount, kind, hour} = event;
    if (!Number.isFinite(amount) || amount <= 0 || !kinds.includes(kind) || !Number.isInteger(hour)) {
      throw new Error('Invalid payment');
    }
    const angle = (hour % 24) * 2 * Math.PI / 24;
    const features = [Math.log1p(amount), ...kinds.map(k => Number(k === kind)),
      Math.sin(angle), Math.cos(angle), ...lookbacks.map(h =>
        Math.log1p(history.filter(row => row.hour < hour && row.hour >= hour - h).length))];
    return features.map((x,i) => Math.min(12, Math.max(-12, (x - center[i]) / scale[i])));
  }
  const payment = linear('target_encoder.0', encode(target)).map(silu);
  const query = linear('query', payment);
  function pool(account, role) {
    const rows = history.flatMap((row, index) => {
      const age = target.hour - row.hour;
      if (age < 1 || age > window) return [];
      return [1, 0].filter(incoming => (incoming ? row.to : row.from) === account)
        .map(incoming => ({row, index, age, incoming}));
    }).sort((a,b) => a.age - b.age || b.index - a.index).slice(0, neighbors);
    const context = Array(width).fill(0);
    if (!rows.length) return {context, rows};
    const pairs = rows.map(({row, age, incoming}) => {
      const message = [...encode(row), Math.log1p(age) / Math.log1p(window), incoming];
      return linear('key_value', linear('message_encoder.0', message).map(silu));
    });
    for (let j = 0; j < width; j += extent) {
      const start = role * width + j;
      const q = query.slice(start, start + extent);
      const logits = pairs.map(pair => dot(q, pair.slice(j, j + extent)) / Math.sqrt(extent));
      const peak = Math.max(...logits);
      const exps = logits.map(x => Math.exp(x - peak));
      const sum = exps.reduce((a,b) => a + b);
      pairs.forEach((pair,i) => {
        const attention = exps[i] / sum;
        (rows[i].attention ??= []).push(attention);
        for (let k = j; k < j + extent; k++) context[k] += attention * pair[width+k];
      });
    }
    return {context, rows};
  }
  const sender = pool(target.from, 0), receiver = pool(target.to, 1);
  const empty = Array(width).fill(0);
  const classify = (a,b) => sigmoid(linear('classifier.2',
    linear('classifier.0', [...payment, ...a, ...b]).map(silu))[0]);
  const neither = classify(empty, empty);
  const senderOnly = classify(sender.context, empty);
  const receiverOnly = classify(empty, receiver.context);
  const both = classify(sender.context, receiver.context);
  return {neither, senderOnly, receiverOnly, both,
    senderEffect: (senderOnly-neither + both-receiverOnly) / 2,
    receiverEffect: (receiverOnly-neither + both-senderOnly) / 2,
    sender: sender.rows, receiver: receiver.rows};
}
