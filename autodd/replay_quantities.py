"""Normalize explicit numbers and ordinal modifiers for the private replay guard."""
import re

DIGITS = re.compile(r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+")
ORDINAL_FORMS = {
    "перв":1,"втор":2,"трет":3,"четверт":4,"пят":5,"шест":6,"седьм":7,
    "восьм":8,"девят":9,"десят":10,
}
ORDINALS = re.compile(r"\b("+"|".join(ORDINAL_FORMS)+r")(?:ый|ий|ой|ая|яя|ое|ее|ые|ие|ого|его|ому|ему|ым|им|ую|юю|ом|ем|ой|ей|ых|их|ыми|ими|ьего|ьему|ьим|ьем|ью|ьей|ьих|ьими)\b")


def normalized_quantities(text):
    text = text.lower().replace("ё","е")
    values = [(m.start(),int(re.sub(r"\s","",m.group()))) for m in DIGITS.finditer(text)]
    values.extend((m.start(),ORDINAL_FORMS[m[1]]) for m in ORDINALS.finditer(text))
    return tuple(value for _,value in sorted(values))


def quantity_conflict(early, later):
    """Report changed quantities. A later addition alone doesn't erase a detail."""
    a,b=normalized_quantities(early),normalized_quantities(later)
    if not a:
        return False
    # Preserve order and multiplicity, but allow a later elaboration.
    sequence=iter(b)
    return not all(any(value==candidate for candidate in sequence) for value in a)

CARDINALS = {
    "два":2,"две":2,"три":3,"четыре":4,"пять":5,"шесть":6,
    "семь":7,"восемь":8,"девять":9,"десять":10,
}
UNIT_FORMS = {
    "hour":r"час(?:а|ов)?",
    "day":r"(?:день|дня|дней|суток)",
    "week":r"недел(?:я|и|ь|ю)",
    "month":r"месяц(?:а|ев)?",
    "year":r"(?:год|года|лет)",
    "tone":r"тон(?:а|ов)?",
}
UNIT_PATTERN="|".join(f"(?P<{key}>{form})" for key,form in UNIT_FORMS.items())
MEASURE = re.compile(r"\b("+"|".join(CARDINALS)+r"|\d+)\s+(?:"+UNIT_PATTERN+r")\b")


def measured_amount_conflict(early,later):
    """Preserve both the cardinal quantity and its explicit unit."""
    def measures(text):
        return [(m.lastgroup,CARDINALS[m[1]] if m[1] in CARDINALS else int(m[1]))
                for m in MEASURE.finditer(text.lower().replace("ё","е"))]
    previous,final=measures(early),iter(measures(later))
    return not all(any(item==retained for retained in final) for item in previous)
