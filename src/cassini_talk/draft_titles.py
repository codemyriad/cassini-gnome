# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1532: name an untitled meeting from its own transcript, with no model and no download.

The recurring-topic rules come from cassini-summary-llm experiments/d1528, with the filler lists of
d1527 and d1528 merged. Only this meeting's words and recording day are read. Runs on a worker.
"""

import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from threading import Event

# Both languages divide phrases, even within a code-switched turn.
EN = frozenset(
    """
a an the and or but so for on of in at to by from with it this that these those about i we they he she you our
your my their us is was were be are am have has had do did can may could will would should need want not now
just today yes no yeah okay ok hello hi thanks thank um uh like really going discuss discussed talking talk
meeting call sync agreed agree decide decided approve approved reject rejected confirm confirmed cancel
cancelled canceled chose voted signed committed me mine myself yours yourself yourselves him his himself her
hers herself its itself ours ourselves them theirs themselves who whom whose which what when where why how
here there then if as than because while though although until unless since whether nor either neither both
each every any some all more most much many few other another only same such too very also even still already
again ever never always sometimes into out up down over under off through before after between during around
against without across above below beyond near away back further once yet well quite rather been being having
does doing done might must shall cannot ought let lets think thinking thought know knows mean means see saw
say says said saying tell told guess suppose feel believe understand remember sorry please sure right actually
basically probably maybe perhaps exactly obviously definitely simply pretty kind sort something anything
nothing everything someone anyone everyone somebody anybody everybody nobody else go goes gone went get gets
got getting make makes made making take taking look looking come coming give put try trying use using way
thing things good great fine cool nice alright yep yup oh ah hmm mhm umm uhm er hey bye gonna wanna one two
own don doesn isn won didn wasn wouldn shouldn couldn aren haven hasn weren hadn ain guys bit better kinda
sorta gotta dunno alrighty anyhow anyway anyways whatever whoever whenever wherever however otherwise within
among throughout
""".split()  # noqa: SIM905
)
IT = frozenset(
    """
il la lo gli le un una uno e o ma per su di da in con tra fra che al alla del della dei delle degli nel nella
sul sulla questo questa io noi voi loro nostro nostra è sono era siamo abbiamo hanno ha si sì non anche quindi
allora oggi ciao grazie bene cioè come facciamo possiamo dobbiamo parliamo parlare riunione chiamata deciso
decisa decidiamo approvato approvata approviamo confermato confermata scelto scelta rifiutato annullato allo
ai agli alle dal dallo dalla dai dagli dalle dello nei negli nelle nello sullo sui sugli sulle col coi ed od
oppure però perché perchè perche se quando mentre dove chi cui cosa quale quali quanto quanta quanti quante
mai senza ancora già gia poi prima dopo sempre solo più piu meno molto molta molti molte tanto tanta tanti
tante poco poca pochi poche tutto tutti tutta tutte ogni qualche qualcosa qualcuno niente nessuno nulla altro
altra altri altre stesso stessa stessi stesse questi queste quello quella quelli quelle quel quei quegli qui
qua lì là ci ne mi ti vi me te tu lui lei mio mia miei mie tuo tua tuoi tue suo sua suoi sue nostri nostre
vostro vostra vostri vostre così cosi pure proprio infatti invece comunque sei siete ero erano stato stata
stati state essere sia siano sarà sarebbe ho hai avete avere aveva fare fa fai fanno fatto posso può puoi
potete possono devo deve dire dico dici dice detto diciamo penso credo sembra so sai sa sappiamo vedere
vediamo visto andare va vai andiamo voglio vuole vogliamo serve bisogna capire capito tipo magari insomma ecco
praticamente veramente certo giusto esatto beh eh boh mh dunque vabbè vabbé vabbene adesso sto stai sta stiamo
stanno vado faccio dell nell dall sull eri eravamo eravate avevo avevi avevamo avevate avevano avuto po cose
vabbe appunto davvero
""".split()  # noqa: SIM905
)
STOP = EN | IT
TOKEN = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*|\S")
ELISION = re.compile(r"^(?:l|d|all|dall|dell|nell|sull|c|un|quest|quell|anch|cos|com)['’]", re.I)


def topics(turns):
    """Up to two disjoint word pairs said at least twice, most frequent first, as first spelled."""
    counts, surface = Counter(), {}
    for turn in turns:
        previous = None
        for match in TOKEN.finditer(turn):
            word = match.group()
            if article := ELISION.match(word):
                previous = None
                word = word[article.end() :]
            key = word.casefold()
            if (
                not word[0].isalpha()
                or "'" in word
                or "’" in word
                or (key in STOP and word != "AI")
                or len(word) > 40
                or (len(word) < 3 and not word.isupper())
            ):
                previous = None
                continue
            if previous and previous.casefold() != key:
                phrase = previous + " " + word
                counts[phrase.casefold()] += 1
                surface.setdefault(phrase.casefold(), phrase)
            previous = word
    # Two linear passes. Insertion order breaks ties by first occurrence.
    first = max(counts, key=counts.get, default=None)
    if first is None or counts[first] < 2:
        return []
    used = set(first.split())
    second = max((k for k in counts if counts[k] >= 2 and used.isdisjoint(k.split())), key=counts.get, default=None)
    return [surface[first]] + ([surface[second]] if second else [])


def filtered_language(turns):
    """False when the words are clearly in a language whose filler the lists above do not know."""
    from .cohere_language import Evidence

    evidence, size = Evidence(), 0
    try:
        for turn in turns:
            evidence.add(0, ({"text": word} for word in turn[: 8192 - size].split()))
            size += len(turn)
            if size >= 8192:
                break
        return evidence.finish() in ("en", "it", "und")
    except ImportError:
        return True


def recording_day(meeting):
    """The meeting's own calendar day (D95, D112), or None. Never the day the transcript finished."""
    for stored in (meeting.started_at_user, meeting.recorded_at_local):
        if stored:
            return datetime.fromisoformat(stored).date()
    if meeting.started_at_ms is None:
        return None
    start = datetime.fromtimestamp(meeting.started_at_ms / 1000, UTC)
    if meeting.recording_offset_minutes is None:
        return start.astimezone().date()
    return (start + timedelta(minutes=meeting.recording_offset_minutes)).date()


def title(meeting):
    """Recurring topics, else the recording date.

    d1528 falls back to room and date. Here a captured room or window name is the automatic title,
    which D123 never lets a draft replace, so only the date is left to add.
    """
    from .summary_service import spoken_turns

    turns = [body for _name, body in spoken_turns(meeting.words, meeting.speakers)]
    if not turns:
        return ""
    pairs = topics(turns) if filtered_language(turns) else []
    if pairs:
        return " · ".join(pairs)
    day = recording_day(meeting)
    return day.isoformat() if day else ""


def untitled(meeting, metadata):
    """D123's fallback state. A received file's own name (D38.4) is an original title too."""
    from .summary_service import title_allowed

    return (
        metadata["title"] is None
        and title_allowed(meeting, metadata)
        and title_allowed(meeting)
        and not (metadata.get("received") or {}).get("originalName")
    )


def draft(directory, check=lambda: None):
    """Save an instant title for an untitled transcribed meeting. Returns whether one was saved.

    Reading and writing share one Library transaction, so a rename lands wholly before or after it.
    """
    from .library_edits import mutation
    from .meeting_store import read_metadata, update_metadata
    from .summary_service import eligible, load, pending_title

    cancelled = pending_title(directory, Event())
    with mutation(directory):
        check()
        meeting = load(directory)
        if cancelled.is_set() or not eligible(meeting):
            return False
        current = read_metadata(directory)
        if current["revision"] != meeting.metadata.get("revision") or not untitled(meeting, current):
            return False
        value = title(meeting)
        if not value:
            return False
        update_metadata(
            directory, before_commit=check, title=value, titleSource="meeting-window", titleGeneration="instant"
        )
        return True
