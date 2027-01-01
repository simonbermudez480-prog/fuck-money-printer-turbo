"""
Espectador de prueba (FR-78): alguien que no conoce la historia lee el borrador con el dedo en la pantalla y dice dónde se iría.
No juzga los datos ni el estilo, que ya tienen sus controles. El guionista corrige con sus notas, como con las demás.
"""
import difflib
import re
from collections import Counter
from typing import Callable, List, Optional

from pydantic import BaseModel, Field

from src.logger import logger
from src.wiki_media import _tokenize, fold_text

SHORTEST = 0.8  # parte de la extensión pedida que basta si lo demás era relleno
MIN_SCENES = 6
# Una frase que empieza así se apoya en la anterior: sin ella no se entendería.
LEANS = re.compile(r"^\W*(?:all[aíi]|ah[íi]|es[oae]s?|est[oae]s?|aquell\w+|así|por es[oae]|pero|entonces|sin embargo|también|además|desde entonces|a cambio)\b", re.I)
EARLY = 0.4  # contestada antes de esta parte del video, la duda ya no retiene a nadie


class Mark(BaseModel):
    scene: int = Field(description="Número de escena")
    feels: str = Field(description="'sigue', 'sobra', 'aburre' o 'confunde'")
    why: str = Field(description="Por qué te irías aquí, en menos de 14 palabras. Vacío si 'sigue'")


class View(BaseModel):
    question: str = Field(description="Lo que quieres saber tras las dos primeras escenas, como pregunta")
    answered: int = Field(description="Número de la escena en la que esa pregunta queda contestada del todo; 99 si nunca")
    marks: List[Mark] = Field(description="Una por escena, en orden")
    best: int = Field(description="Cuál de las aperturas te haría parar el dedo: 1, 2 o 3")
    loops: bool = Field(description="true si, al terminar la última frase, volver a oír la primera suena a respuesta o a continuación; false si suena a que empieza otra vez")


class Loose(BaseModel):
    scenes: List[int] = Field(description="Números de las escenas que ya no se entienden. Vacía si se entienden todas")


class Leave(BaseModel):
    """Una frase en la que alguien se habría ido, y por qué."""
    line: str
    why: str


class Viewing(BaseModel):
    """Lo que queda guardado con el guion, para enseñárselo a quien lo revisa."""
    question: str = ""
    cut: List[Leave] = Field(default_factory=list)  # ya no están en el guion
    left: List[Leave] = Field(default_factory=list)  # siguen: decide el usuario


def _openings(script) -> List[tuple[str, str]]:
    """Las aperturas que propuso el guionista, cada una con su titular si lo tiene."""
    return [(line.strip(), script.hooks[n].strip() if n < len(script.hooks) else "") for n, line in enumerate(script.openings[:3]) if line.strip()]


def watch(script, ask: Callable, again: bool = False) -> Optional[View]:
    """
    La opinión del espectador, o None si nadie responde: el video sale igual sin ella. `again`: segunda lectura, la del guion
    definitivo; la hace un modelo rápido para no gastar el cupo de los que escriben.
    """
    lines = "\n".join(f"{n}. {s.narration_text}" for n, s in enumerate(script.scenes, 1))
    openings = "\n".join(f"{n}. «{line}»" + (f" · titular «{hook}»" if hook else "") for n, (line, hook) in enumerate(_openings(script), 1))
    try:
        return ask("espectador de prueba", f"""Estás viendo un video corto en el móvil, con el dedo listo para pasar al siguiente. No conoces esta historia ni te importa todavía. Lee el guion escena por escena, en orden, y di en cada una qué te pasa:
- 'sigue': quieres oír la siguiente, porque algo ha quedado en el aire, ha cambiado o te ha sorprendido.
- 'sobra': si se quitara, la historia se entendería igual y no perderías nada. Suelen ser cargos, premios, profesores, estudios, fechas, viajes, títulos de obras y actuaciones que se suman sin cambiar nada.
- 'aburre': hace falta para entender lo que viene, pero no hay nada en juego en esa frase.
- 'confunde': no se entiende sin saber más, o no se ve qué tiene que ver con lo anterior.
Sé exigente y justo: en un buen guion la mayoría son 'sigue'; en uno flojo puede sobrar la tercera parte. No juzgues si es verdad ni si está bien escrito, y contesta en español y solo con lo que dice el guion.

GUION
{lines}

OTRAS APERTURAS POSIBLES
{openings or '1. La del guion.'}""", View, quick=again, patience=60 if again else 90)
    except ConnectionError:
        raise
    except Exception as exc:
        logger.warning("Sin espectador de prueba ({}): el guion sigue como está.", str(exc)[:120])
        return None


def _where(line: str, kind: str, script):
    """
    La escena que aún dice eso, o None. Lo que sobra sigue sobrando aunque se cuente con otras palabras; lo aburrido o confuso se
    da por arreglado en cuanto se reescribe.
    """
    plain, said = fold_text(line), _tokenize(line)
    for scene in script.scenes:
        same = difflib.SequenceMatcher(None, plain, fold_text(scene.narration_text)).ratio() > 0.8
        if same or kind == "sobra" and said and len(said & _tokenize(scene.narration_text)) >= 0.45 * len(said):
            return scene
    return None


def _marked(view: View, draft, kinds: tuple = ("sobra", "aburre", "confunde")) -> List[tuple[str, str, str]]:
    """(qué le pasa, por qué, frase) de cada escena señalada en el borrador que leyó."""
    found = [(m.feels.strip().lower(), m.why.strip().rstrip("."), m.scene) for m in view.marks]
    return [(kind, why or kind, draft.scenes[n - 1].narration_text) for kind, why, n in found if kind in kinds and 1 <= n <= len(draft.scenes)]


def notes(view: View, draft, now) -> List[str]:
    """
    Instrucciones para corregir `now`, la versión actual del borrador que leyó el espectador. En las siguientes versiones solo
    se insiste con lo que sobra o confunde: una frase aburrida que el guionista conserva suele hacer falta.
    """
    first = now is draft or [s.narration_text for s in now.scenes] == [s.narration_text for s in draft.scenes]
    found, doubt = [], f"«{view.question.strip()}»"
    for kind, why, line in _marked(view, draft):
        scene = _where(line, kind, now)
        if not scene or kind == "aburre" and not first:
            continue
        fix = {"sobra": f"Quítala, o cuenta en su lugar un hecho que complique la historia o que acerque a {doubt}.",
               "aburre": "Haz que en esa frase haya algo en juego, o une lo imprescindible a la escena vecina.",
               "confunde": "Di lo que falta para entenderla, o enlázala con la anterior."}[kind]
        found.append(f"Escena {scene.scene_id}, «{scene.narration_text}»: quien no conoce la historia se iría aquí ({why}). {fix}")
    if not first:
        return found
    scenes = len(draft.scenes)
    if scenes >= 6 and 1 < view.answered <= scenes * EARLY:
        found.append(f"La duda que engancha, {doubt}, ya está contestada en la escena {view.answered} de {scenes}. Da solo una parte al principio y guarda lo que falta para el último tercio.")
    options = _openings(draft)
    if 2 <= view.best <= len(options):
        line, hook = options[view.best - 1]
        found.append(f"Abre con «{line}»" + (f" y el titular «{hook}»" if hook else "") + ": engancha más. Ponla la primera en 'openings' y adapta la escena 2.")
    if not view.loops:
        found.append(f"El video se repite solo y la última frase no enlaza con la primera («{draft.scenes[0].narration_text}»). Cambia 'closing_question' por una pregunta que esa primera frase pueda contestar o continuar.")
    if any(kind == "sobra" for kind, _, _ in _marked(view, draft)):
        found.append("No rellenes lo que quites: un video más corto retiene mejor que uno con relleno.")
    return found


def _loose(scenes: list, ask: Callable) -> List[int]:
    """Qué escenas dejan de entenderse tras un corte, por su puesto en lo que queda."""
    lines = "\n".join(f"{n}. {s.narration_text}" for n, s in enumerate(scenes, 1))
    return ask("cortes del guion", f"""A este guion de un video corto se le han quitado escenas. Léelo en orden, sin imaginar lo que falta, y di qué escenas ya no se entienden:
- un «la», «lo», «ellos», «allí», «ese» o un sujeto callado que apunta a algo que ya no se ha dicho;
- una consecuencia sin su causa, o un salto de tiempo o de lugar que desconcierta.
Que falte un detalle o que la historia vaya deprisa no es un problema.

{lines}""", Loose, quick=True, patience=45).scenes


def trim(view: View, draft, script, least: int, ask: Callable) -> int:
    """
    Quita lo que sobra y el guionista no quitó, mientras queden `least` palabras. La marca dice que sin esa frase la historia se
    entiende igual; aun así no se toca si la siguiente se apoya en ella. Empieza por las que menos comparten con las demás: lo que
    se vuelve a nombrar suele preparar algo. Después, alguien lee lo que queda: si una escena ya no se entiende, vuelve la que la
    precedía, y si no hay quien lo compruebe no se quita nada. Devuelve cuántas quitó.
    """
    told = Counter(word for s in script.scenes for word in _tokenize(s.narration_text))
    ties = lambda scene: sum(told[word] > 1 for word in _tokenize(scene.narration_text))
    spare = {s.scene_id for kind, _, line in _marked(view, draft) if kind == "sobra" and (s := _where(line, kind, script)) and "?" not in s.narration_text}
    size = lambda scene: len(scene.narration_text.split())
    left, words = list(script.scenes), sum(map(size, script.scenes))
    while len(left) > MIN_SCENES:
        # Ni la primera ni la última: son el gancho y el cierre.
        free = [s for s, after in zip(left[1:], left[2:]) if s.scene_id in spare and words - size(s) >= least and not LEANS.match(after.narration_text)]
        if not free:
            break
        scene = min(free, key=lambda s: (ties(s), size(s)))
        words -= size(scene)
        left.remove(scene)
    kept, order = {s.scene_id for s in left}, [s.scene_id for s in script.scenes]
    try:
        for _ in range(3):
            if len(kept) == len(order):
                break
            now = [n for n in order if n in kept]
            before = {order[order.index(now[k - 1]) - 1] for k in _loose([s for s in script.scenes if s.scene_id in kept], ask) if 1 < k <= len(now)}
            if before <= kept:
                break
            kept |= before
    except ConnectionError:
        raise
    except Exception as exc:
        logger.warning("No se pudo comprobar el recorte ({}): el guion se queda entero.", str(exc)[:120])
        return 0
    script.scenes = [s for s in script.scenes if s.scene_id in kept]
    return len(order) - len(kept)


def summary(view: View, draft, final, last: Optional[tuple[View, object]] = None, kinds: tuple = ("sobra", "aburre", "confunde")) -> Viewing:
    """
    Qué se arregló y qué sigue en el guion definitivo. `last`: la segunda lectura y el guion que leyó; de ella no se enseña lo que
    aburre pero hace falta, porque ya no hay corrección que lo arregle.
    """
    seen = [(Leave(line=scene.narration_text if (scene := _where(line, kind, final)) else line, why=why), scene) for kind, why, line in _marked(view, draft, kinds)]
    now = summary(*last, final, kinds=("sobra", "confunde")).left if last else [leave for leave, stays in seen if stays]
    return Viewing(question=view.question.strip(), cut=[leave for leave, stays in seen if not stays], left=now)
