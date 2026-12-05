"""Builds starter_seed_v1.json and VALIDATES every entry with the real level rules.

This is a STARTER sample (about 40 words across all five levels, lengths 3 to 31 letters), written by the build.
It is NOT the launch bank: the plan needs 300+ words per level for Levels 1-4 and 150 for Level 5, all human
reviewed. IPA, spelling variety and usage notes MUST be checked by a person before publishing.

    cd backend && PYTHONPATH=. python -m app.vocabulary.seed.build_starter_seed
"""
from __future__ import annotations

import json
import pathlib

from app.vocabulary.draft import parse_word
from app.vocabulary.duplicates import DuplicateIndex
from app.vocabulary.validators import check_word

OUT = pathlib.Path(__file__).with_name("starter_seed_v1.json")
ENTRIES: list[dict] = []


def e(head, level, topic, pos, definition, example, ipa, syl, syn=(), ant=(), rel=(), usage="", mistakes=""):
    ENTRIES.append({"headword": head, "level": level, "topic": topic,
                    "senses": [{"pos": pos, "definition": definition, "examples": [example]}],
                    "synonyms": list(syn), "antonyms": list(ant), "related": list(rel),
                    "pronunciation": {"ipa": ipa, "syllables": syl}, "etymology": "",
                    "common_mistakes": mistakes, "usage_note": usage})


# ---- Level 1 (headwords up to 7 letters)
e("big", 1, "Everyday Life", "adjective", "Large in size or amount.", "We live in a big house.", "/bɪɡ/", "big", ["large"], ["small"], ["huge"])
e("water", 1, "Food and Drink", "noun", "The clear liquid that we drink.", "Please drink more water today.", "/ˈwɔːtə/", "wa-ter", [], [], ["drink"])
e("friend", 1, "Family and Friends", "noun", "A person you like and know well.", "My friend helps me with homework.", "/frend/", "friend", ["pal"], ["enemy"], ["buddy"])
e("kitchen", 1, "Home", "noun", "The room where food is cooked.", "Mum is cooking in the kitchen.", "/ˈkɪtʃɪn/", "kit-chen", [], [], ["cook"])
e("happy", 1, "Emotions and Feelings", "adjective", "Feeling glad and pleased.", "The children are happy today.", "/ˈhæpi/", "hap-py", ["glad"], ["sad"], ["smile"])
# ---- Level 2 (up to 10)
e("borrow", 2, "Everyday Life", "verb", "To take something and give it back later.", "Can I borrow your pen, please?", "/ˈbɒrəʊ/", "bor-row", [], ["lend"], ["loan"])
e("journey", 2, "Travel", "noun", "A trip from one place to another.", "The journey to the city takes two hours.", "/ˈdʒɜːni/", "jour-ney", ["trip"], [], ["travel"])
e("enormous", 2, "Everyday Life", "adjective", "Very, very big.", "An enormous tree stood by the road.", "/ɪˈnɔːməs/", "e-nor-mous", ["huge"], ["tiny"], ["giant"])
e("celebrate", 2, "Everyday Life", "verb", "To do something special on a happy day.", "We celebrate her birthday every year.", "/ˈselɪbreɪt/", "cel-e-brate", [], [], ["party"])
e("neighbor", 2, "Family and Friends", "noun", "A person who lives close to you.", "Our neighbor has a friendly dog.", "/ˈneɪbə/", "neigh-bor", [], [], ["street"])
# ---- Level 3 (up to 13)
e("hesitate", 3, "Emotions and Feelings", "verb", "To pause because you are not sure what to do.", "She did not hesitate to help her friend.", "/ˈhezɪteɪt/", "hes-i-tate", ["pause"], ["rush"], ["doubt"])
e("reluctant", 3, "Emotions and Feelings", "adjective", "Not wanting to do something.", "He was reluctant to speak in public.", "/rɪˈlʌktənt/", "re-luc-tant", ["unwilling"], ["eager"], ["hesitate"])
e("relocate", 3, "Work and Business", "verb", "To move to a new place, for example for work.", "The firm will relocate to a bigger city.", "/ˌriːləʊˈkeɪt/", "re-lo-cate", ["move"], ["stay"], ["transfer"])
e("abundant", 3, "Nature and Environment", "adjective", "Existing in large amounts.", "Fresh fruit is abundant in summer.", "/əˈbʌndənt/", "a-bun-dant", ["plentiful"], ["scarce"], ["plenty"])
e("negotiate", 3, "Work and Business", "verb", "To talk with people to reach an agreement.", "They will negotiate a fair price.", "/nɪˈɡəʊʃieɪt/", "ne-go-ti-ate", ["bargain"], [], ["deal"])
e("environmental", 3, "Nature and Environment", "adjective", "Relating to the natural world around us.", "Plastic waste is a big environmental problem.", "/ɪnˌvaɪrənˈmentl/", "en-vi-ron-men-tal", [], [], ["nature"])
# ---- Level 4 (up to 17)
e("meticulous", 4, "Character and Personality", "adjective", "Very careful about small details.", "She keeps meticulous records of every sale.", "/məˈtɪkjələs/", "me-tic-u-lous", ["precise"], ["careless"], ["thorough"])
e("substantiate", 4, "Society and Law", "verb", "To prove that something is true with evidence.", "You must substantiate your claim with documents.", "/səbˈstænʃieɪt/", "sub-stan-ti-ate", ["prove"], ["disprove"], ["evidence"])
e("unprecedented", 4, "Society and Law", "adjective", "Never done or known before.", "The storm caused unprecedented damage to the town.", "/ʌnˈpresɪdentɪd/", "un-prec-e-dent-ed", ["unheard-of"], ["usual"], ["novel"])
e("interdependence", 4, "Society and Law", "noun", "A situation in which people or things need each other.", "Trade creates interdependence between countries.", "/ˌɪntədɪˈpendəns/", "in-ter-de-pen-dence", [], ["autonomy"], ["reliance"])
e("conscientious", 4, "Character and Personality", "adjective", "Careful to do your work well and properly.", "A conscientious nurse checks every detail twice.", "/ˌkɒnʃiˈenʃəs/", "con-sci-en-tious", ["diligent"], ["lazy"], ["careful"])
e("misrepresentation", 4, "Society and Law", "noun", "A false or unfair description of something.", "The contract was cancelled because of misrepresentation.", "/ˌmɪsreprɪzenˈteɪʃn/", "mis-rep-re-sen-ta-tion", [], [], ["deceit"])
# ---- Level 5 (7 to 31)
e("ubiquitous", 5, "Language and Literature", "adjective", "Seeming to be present everywhere at the same time.", "Smartphones have become ubiquitous in modern cities.", "/juːˈbɪkwɪtəs/", "u-biq-ui-tous", ["omnipresent"], ["rare"], ["pervasive"])
e("ephemeral", 5, "Philosophy", "adjective", "Lasting for only a very short time.", "Fame in the digital age can be strikingly ephemeral.", "/ɪˈfemərəl/", "e-phem-er-al", ["fleeting"], ["permanent"], ["transient"])
e("magnanimous", 5, "Character and Personality", "adjective", "Generous and forgiving, especially toward a rival.", "The champion was magnanimous in victory.", "/mæɡˈnænɪməs/", "mag-nan-i-mous", ["generous"], ["petty"], ["noble"])
e("incomprehensibility", 5, "Language and Literature", "noun", "The quality of being impossible to understand.", "The incomprehensibility of the legal document frustrated every reader.", "/ˌɪnkɒmprɪˌhensəˈbɪləti/", "in-com-pre-hen-si-bil-i-ty", [], ["clarity"], ["obscurity"])
e("counterintuitively", 5, "Philosophy", "adverb", "In a way that is the opposite of what you would expect.", "Counterintuitively, the smaller team won the argument.", "/ˌkaʊntərɪnˈtjuːɪtɪvli/", "coun-ter-in-tu-i-tive-ly", [], [], ["paradoxically"])
e("uncharacteristically", 5, "Character and Personality", "adverb", "In a way that is not typical of a person or thing.", "She was uncharacteristically quiet during the whole meeting.", "/ˌʌnkærəktəˈrɪstɪkli/", "un-char-ac-ter-is-ti-cal-ly", [], [], ["atypically"])
e("otorhinolaryngology", 5, "Medicine", "noun", "The branch of medicine dealing with the ear, nose and throat.", "She trained in otorhinolaryngology before opening her own clinic.", "/ˌəʊtəʊˌraɪnəʊˌlærɪŋˈɡɒlədʒi/", "o-to-rhi-no-lar-yn-gol-o-gy", [], [], ["surgeon"])
e("psychopharmacological", 5, "Medicine", "adjective", "Relating to the effects of drugs on the mind and behaviour.", "The team published a psychopharmacological study of anxiety treatments.", "/ˌsaɪkəʊˌfɑːməkəˈlɒdʒɪkl/", "psy-cho-phar-ma-co-log-i-cal", [], [], ["drug"])
e("electroencephalography", 5, "Medicine", "noun", "A method of recording the electrical activity of the brain.", "Doctors used electroencephalography to study her sleep.", "/ɪˌlektrəʊenˌsefəˈlɒɡrəfi/", "e-lec-tro-en-ceph-a-log-ra-phy", [], [], ["brain"], "Often shortened to EEG.")
e("antidisestablishmentarianism", 5, "Politics and Government", "noun", "Opposition to removing the official status of an established church.", "Students often cite antidisestablishmentarianism as a famously long English word.", "/ˌæntidɪsɪˌstæblɪʃmənˈteəriənɪzəm/", "an-ti-dis-es-tab-lish-men-tar-i-an-ism", [], [], ["church"], "Mostly used as an example of a very long word.")
e("hippopotomonstrosesquipedalian", 5, "Language and Literature", "adjective", "Related to very long words.", "The professor made a hippopotomonstrosesquipedalian joke about dictionaries.", "/ˌhɪpəˌpɒtəˌmɒnstrəˌseskwɪpɪˈdeɪliən/", "hip-po-pot-o-mon-stro-ses-qui-pe-da-li-an", [], [], ["wordy"], "A humorous, rarely used word.")
e("dichlorodiphenyltrichloroethane", 5, "Science", "noun", "The full chemical name of the insecticide known as DDT.", "Dichlorodiphenyltrichloroethane was widely sprayed before it was banned in many countries.", "/daɪˌklɔːrəʊdaɪˌfenɪltraɪˌklɔːrəʊˈeθeɪn/", "di-chlo-ro-di-phen-yl-tri-chlo-ro-eth-ane", [], [], ["insecticide"], "Almost always written and spoken as DDT.")


def _load_extra() -> None:
    """Add the extra seed words (levels 1-5) kept in separate files so this one stays readable."""
    import importlib
    for name in ("extra_entries_l1_l2", "extra_entries_l3", "extra_entries_l4", "extra_entries_l5"):
        try:
            module = importlib.import_module(f"app.vocabulary.seed.{name}")
        except ModuleNotFoundError:
            continue
        for row in module.ROWS:
            e(*row)


def main() -> None:
    _load_extra()
    index, bad = DuplicateIndex(), 0
    for raw in ENTRIES:
        try:
            draft = parse_word(raw)
            rep = check_word(draft, raw["level"], index=index)
        except Exception as exc:  # noqa: BLE001
            print("SCHEMA FAIL", raw["headword"], exc)
            bad += 1
            continue
        if rep.errors:
            print("FAIL", raw["headword"], rep.length, rep.errors)
            bad += 1
        else:
            index.add(draft.headword)
    if bad:
        raise SystemExit(f"{bad} seed entries failed validation; not writing the file")
    OUT.write_text(json.dumps(ENTRIES, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    longest = max(len(e["headword"]) for e in ENTRIES)
    print(f"wrote {len(ENTRIES)} entries to {OUT.name} (longest headword: {longest} letters)")


if __name__ == "__main__":
    main()
