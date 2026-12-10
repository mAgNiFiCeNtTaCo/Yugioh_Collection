// Look-up buttons for the phone's card view: eBay sold listings, PriceCharting, and for Japanese and
// Asian-English copies Yuyu-tei and TCG Republic. The same addresses as the PC page (web/js/card.js). They
// open in Safari; the phone and the PC read nothing from these sites.
import { h } from './phone-api.js';

export const ASIAN = { JP: 'Japanese', AE: 'Asian English' };

// The set code as printed on a Japanese or Asian-English copy. The one place the phone works it out: the
// server's own answer (card.asian_code) when it sends one, else the English code with -JP or -AE in place of
// -EN (RA05-EN085 -> RA05-JP085). The guess is not always right: then the shop's search shows nothing and the
// name search on eBay still works.
export function asianCode(card) {
  if (card.asian_code) return String(card.asian_code);
  const code = String(card.set_code || '');
  const tag = card.language === 'JP' ? 'JP' : 'AE';
  return code.replace(/-(EN|E|JP|JA|AE|A|KR)(?=[0-9A-Z]*\d)/, '-' + tag);
}

const link = (id, href, text) => h('a', { class: 'btn small look', id, href, target: '_blank', rel: 'noopener noreferrer' }, text);

/** card: { name, set_code, rarity, language, asian_code? }. Returns the buttons, or [] without a name. */
export function lookupLinks(card) {
  if (!card || !card.name) return [];
  const ebayWords = [card.name, card.set_code, card.rarity, ASIAN[card.language]].filter(Boolean).join(' ');
  const out = [
    link('ebay-link', 'https://www.ebay.com/sch/i.html?_nkw=' + encodeURIComponent(ebayWords) + '&LH_Sold=1&LH_Complete=1',
      'eBay sold listings'),
    link('pricecharting-link', 'https://www.pricecharting.com/search-products?type=prices&q='
      + encodeURIComponent([card.name, card.set_code].filter(Boolean).join(' ')), 'PriceCharting'),
  ];
  if (ASIAN[card.language]) {
    const code = asianCode(card);
    if (card.language === 'JP' && code) {
      out.push(link('yuyutei-link', 'https://yuyu-tei.jp/sell/ygo/s/search?search_word=' + encodeURIComponent(code),
        'Yuyu-tei (yen)'));
    }
    out.push(link('tcgrepublic-link', 'https://www.google.com/search?q='
      + encodeURIComponent('site:tcgrepublic.com ' + (code || card.name)), 'TCG Republic'));
  }
  return out;
}
