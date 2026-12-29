"""First names that can mean the same person: TMDB may say James where the screen says Jim."""

_SHORT = {
    "abraham": "abe", "alan": "al", "albert": "al bert bertie", "alexander": "alex al alec sandy",
    "alexandra": "alex alexa sandra sandy", "alfred": "al alf alfie fred", "allan": "al", "allen": "al",
    "amanda": "mandy", "andrew": "andy drew", "anthony": "tony", "antonio": "tony", "arthur": "art artie",
    "barbara": "barb barbie", "barnabas": "barney", "benjamin": "ben benji benny", "bernard": "bernie",
    "bradford": "brad", "bradley": "brad", "calvin": "cal", "cameron": "cam", "catherine": "cathy cate cat",
    "charles": "charlie charley chuck chas", "christian": "chris", "christina": "chris chrissy tina",
    "christine": "chris chrissy tina", "christopher": "chris kit topher", "clifford": "cliff",
    "clinton": "clint", "cynthia": "cindy", "daniel": "dan danny", "david": "dave davey",
    "deborah": "deb debbie", "dennis": "denny", "dominic": "dom", "donald": "don donnie",
    "dorothy": "dot dottie", "douglas": "doug", "edgar": "ed eddie", "edmund": "ed eddie",
    "edward": "ed eddie ted ned", "edwin": "ed eddie", "eleanor": "ellie nell",
    "elizabeth": "liz lizzie beth betsy betty eliza libby", "eugene": "gene", "ezekiel": "zeke",
    "francis": "frank frankie", "franklin": "frank frankie", "frederic": "fred",
    "frederick": "fred freddie freddy", "gabriel": "gabe", "geoffrey": "geoff", "gerald": "gerry jerry",
    "gerard": "gerry", "gilbert": "gil", "gregory": "greg", "harold": "hal harry", "harvey": "harv",
    "henry": "hank harry", "herbert": "herb bert", "howard": "howie", "isaac": "ike", "jacob": "jake",
    "jacqueline": "jackie", "james": "jim jimmy jamie", "janet": "jan", "jeffrey": "jeff",
    "jennifer": "jen jenny jenn", "jeremiah": "jerry", "jeremy": "jerry", "jerome": "jerry",
    "jessica": "jess jessie", "john": "jack johnny jon", "jonathan": "jon jonny", "joseph": "joe joey",
    "joshua": "josh", "judith": "judy", "katherine": "kate kathy katie kat", "kathleen": "kathy kate katie",
    "kathryn": "kate kathy katie", "kenneth": "ken kenny", "kimberly": "kim", "lawrence": "larry",
    "leonard": "len lenny leo", "leslie": "les", "lewis": "lew", "louis": "lou",
    "margaret": "maggie meg peggy marge", "martin": "marty", "matthew": "matt",
    "maximilian": "max", "maxwell": "max", "melvin": "mel", "michael": "mike mikey mick mickey", "michelle": "shelly",
    "mitchell": "mitch", "nathan": "nate", "nathaniel": "nate nat", "nicholas": "nick nicky", "nicolas": "nick",
    "norman": "norm", "oliver": "ollie", "pamela": "pam", "patricia": "pat patty tricia trish",
    "patrick": "pat paddy", "peter": "pete", "philip": "phil", "phillip": "phil", "randall": "randy",
    "randolph": "randy", "raymond": "ray", "rebecca": "becky", "reginald": "reggie",
    "richard": "rick ricky rich dick", "robert": "rob robbie bob bobby", "roderick": "rod", "rodney": "rod",
    "ronald": "ron ronnie", "russell": "russ", "samantha": "sam", "samuel": "sam sammy", "sidney": "sid",
    "stanley": "stan", "stephen": "steve steven", "steven": "steve", "stewart": "stu", "stuart": "stu",
    "susan": "sue susie", "terence": "terry", "terrence": "terry", "theodore": "ted teddy theo",
    "theresa": "terry tess", "thomas": "tom tommy", "timothy": "tim timmy", "tobias": "toby", "victor": "vic",
    "victoria": "vicky tori", "vincent": "vince vinnie", "virginia": "ginny", "walter": "walt", "wesley": "wes",
    "william": "bill billy will willie liam", "winston": "win", "zachary": "zach zack",
}


def _by_name() -> dict[str, frozenset[str]]:
    meant: dict[str, set[str]] = {}
    for full, shorter in _SHORT.items():
        for short in shorter.split():
            meant.setdefault(short, set()).add(full)
    same = {name: set(fulls) for name, fulls in meant.items()}
    for full, shorter in _SHORT.items():
        same.setdefault(full, set()).update(shorter.split())
    for name, fulls in meant.items():  # Bill and Billy, but not Ted and Ed, which can be two people
        same[name] |= {other for other in meant if other != name and meant[other] == fulls}
    return {name: frozenset(others) for name, others in same.items()}


SAME_NAME = _by_name()


def same_first_name(a: str, b: str) -> bool:
    return a == b or b in SAME_NAME.get(a, ())
