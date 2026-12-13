// Short labels and direction for the order-flow flags (backend/wickwall/flow.py FLAGS), shared by the chart marks and
// the order-flow panel.
const BULL = new Set(['absorb_bull', 'div_bull', 'fade_bull', 'big_buy_in']);
const SHORT = {
  absorb_bull: 'Absorb ↑', absorb_bear: 'Absorb ↓', div_bull: 'Div ↑', div_bear: 'Div ↓',
  fade_bull: 'Fade ↑', fade_bear: 'Fade ↓', big_buy_in: 'Big buy', big_sell_in: 'Big sell',
};
export const flowMarkText = (code) => SHORT[code] || code;
export const flowIsBull = (code) => BULL.has(code);
