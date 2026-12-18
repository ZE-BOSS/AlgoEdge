"""Decode the TradingView VOL GRID setting index into its name (same order as tradingview/vol_grid_settings_test.pine)."""
def name(i):
    i = int(i)
    if i < 60:
        tp = [0.5, 1, 1.5, 2, 'zone'][i % 5]; hold = 'day' if (i // 5) % 2 == 0 else 'week'
        be = (i // 10) % 2 == 1; tr = ['', 'daily trend', '4H trend'][i // 20]
        s = 'VZR-4H ' + (f'{tp}R' if tp != 'zone' else 'next zone') + ' ' + hold
    else:
        k = i - 60; tp = [1, 1.5, 2, 3][k % 4]; hold = 'day' if (k // 4) % 2 == 0 else 'week'; be = k // 8 == 1; tr = ''
        s = f'VTR-4H {tp}R {hold}'
    return s + (' +BE' if be else '') + (' ' + tr if tr else '')
if __name__ == '__main__':
    for i in [0,1,2,7,8,9,17,18,20,21,25,28,38,62,64,69,71,73,75,65,67]: print(i, name(i))
