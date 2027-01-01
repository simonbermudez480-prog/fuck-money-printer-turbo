"""
Generador infinito y no repetitivo de rondas históricas para «El Cronista IA LIVE».
- 12 categorías globales y latinoamericanas + bancos curados extensos (Trivia, Mito o Verdad, Adivina el Personaje y Duelos).
- Memoria persistente en `live_avatar/cache/used_topics.json` (máx. 300 temas) para no repetir temas entre sesiones.
- Generación dinámica con Cloudflare Workers AI y precarga de imágenes verificadas de Wikipedia Commons.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import unicodedata
from pathlib import Path
from typing import Optional

import requests
from requests.adapters import HTTPAdapter

from src.logger import logger


_HTTP_SESSION = requests.Session()
_HTTP_ADAPTER = HTTPAdapter(pool_connections=4, pool_maxsize=4)
_HTTP_SESSION.mount("https://", _HTTP_ADAPTER)
_HTTP_SESSION.mount("http://", _HTTP_ADAPTER)


LIVE_CACHE_DIR = Path(__file__).resolve().parent / "cache"
DEFAULT_USED_TOPICS_PATH = LIVE_CACHE_DIR / "used_topics.json"
MAX_USED_TOPICS = 300

CATEGORIES: list[str] = [
    "Civilizaciones Antiguas",
    "Grandes Misterios Históricos",
    "Inventos y Ciencia",
    "Espías y Estafas Legendarias",
    "Batallas Épicas del Mundo",
    "Latinoamérica e Independencia",
    "Mujeres que Cambiaron la Historia",
    "Edad Media, Vikingos y Samuráis",
    "Guerra Fría y Carrera Espacial",
    "Expediciones Extremas",
    "Arte, Genios y Arquitectura",
    "Curiosidades Verificadas",
]


def _norm_topic(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


# ---------------------------------------------------------------------------
# Bancos curados globales + Latinoamérica (respaldo instantáneo sin repetir)
# ---------------------------------------------------------------------------

TRIVIA_BANK: list[dict] = [
    {"id": "t01", "category": "Latinoamérica e Independencia", "topic": "José Prudencio Padilla", "era": "1823 · Lago de Maracaibo",
     "question": "¿En qué batalla naval decisiva de 1823 triunfó José Prudencio Padilla?",
     "options": {"A": "Lago de Maracaibo", "B": "Trafalgar", "C": "Carabobo"}, "correct": "A",
     "fact": "El 24 de julio de 1823, Padilla destruyó la escuadra realista en Maracaibo y selló la independencia.",
     "image_query": "Batalla naval del Lago de Maracaibo", "cover_hint": "padilla"},
    {"id": "t02", "category": "Latinoamérica e Independencia", "topic": "José Félix Ribas", "era": "1814 · La Victoria",
     "question": "¿Con quiénes defendió José Félix Ribas La Victoria el 12 de febrero de 1814?",
     "options": {"A": "Marinos británicos", "B": "Estudiantes y seminaristas", "C": "Húsares franceses"}, "correct": "B",
     "fact": "Ante la falta de tropas, Ribas lideró a cientos de jóvenes universitarios y seminaristas bajo su famosa proclama.",
     "image_query": "José Félix Ribas", "cover_hint": "jose-felix-ribas"},
    {"id": "t03", "category": "Espías y Estafas Legendarias", "topic": "El Emperador Norton I", "era": "1859 · San Francisco",
     "question": "¿Cómo se llamaba el ciudadano de San Francisco que se autoproclamó Emperador de EE. UU.?",
     "options": {"A": "Norton I", "B": "MacGregor II", "C": "Maximiliano"}, "correct": "A",
     "fact": "Joshua Norton imprimió su propio dinero en 1859, y comercios y policías locales le rindieron homenaje.",
     "image_query": "Emperor Norton", "cover_hint": "norton"},
    {"id": "t04", "category": "Espías y Estafas Legendarias", "topic": "Juan Pujol Garbo", "era": "1944 · Día D",
     "question": "¿Qué potencia condecoró al espía doble «Garbo» además de los Aliados?",
     "options": {"A": "Alemania nazi", "B": "Imperio otomano", "C": "Japón imperial"}, "correct": "A",
     "fact": "Juan Pujol recibió la Cruz de Hierro alemana y la Orden del Imperio Británico por su red falsa de 27 agentes.",
     "image_query": "Juan Pujol Garcia", "cover_hint": "27-agentes"},
    {"id": "t05", "category": "Curiosidades Verificadas", "topic": "La Guerra del Emú", "era": "1932 · Australia",
     "question": "¿Qué país envió soldados con ametralladoras en 1932 para enfrentar una plaga de aves gigantes?",
     "options": {"A": "Nueva Zelanda", "B": "Sudáfrica", "C": "Australia"}, "correct": "C",
     "fact": "El ejército australiano disparó miles de balas contra 20.000 emúes, pero las aves ganaron la campaña.",
     "image_query": "Emu War Australia", "cover_hint": "emu"},
    {"id": "t06", "category": "Batallas Épicas del Mundo", "topic": "Caballería contra barcos", "era": "1795 · Den Helder",
     "question": "¿Qué hazaña insólita ocurrió en 1795 entre la caballería francesa y la flota neerlandesa?",
     "options": {"A": "Capturaron barcos en hielo", "B": "Volaron en globos", "C": "Hundieron submarinos"}, "correct": "A",
     "fact": "El mar congelado permitió que húsares a caballo capturaran 14 navíos de guerra atrapados en el hielo.",
     "image_query": "Capture of the Dutch fleet at Den Helder", "cover_hint": "caballeria-conquisto-barcos"},
    {"id": "t07", "category": "Latinoamérica e Independencia", "topic": "Antonio José de Sucre", "era": "1824 · Ayacucho",
     "question": "¿Qué título recibió Antonio José de Sucre tras vencer en la Batalla de Ayacucho?",
     "options": {"A": "Gran Mariscal de Ayacucho", "B": "Duque de Caracas", "C": "Almirante del Sur"}, "correct": "A",
     "fact": "Con apenas 29 años, Sucre dirigió la victoria definitiva que consolidó la independencia sudamericana.",
     "image_query": "Antonio José de Sucre", "cover_hint": "sucre"},
    {"id": "t08", "category": "Batallas Épicas del Mundo", "topic": "Batalla de Karánsebes", "era": "1788 · Imperio austríaco",
     "question": "¿Contra quién peleó realmente el ejército austríaco en la Batalla de Karánsebes en 1788?",
     "options": {"A": "Contra sí mismo", "B": "Contra vikingos", "C": "Contra piratas"}, "correct": "A",
     "fact": "Una pelea nocturna por barriles de aguardiente desató fuego amigo entre sus propios regimientos.",
     "image_query": "Battle of Karansebes", "cover_hint": "karansebes"},
    {"id": "t09", "category": "Espías y Estafas Legendarias", "topic": "Gregor MacGregor y Poyais", "era": "1822 · Londres",
     "question": "¿Qué vendió el escocés Gregor MacGregor a cientos de inversionistas en Londres en 1822?",
     "options": {"A": "Un país que no existía", "B": "Oro de la Atlántida", "C": "Acciones del Canal"}, "correct": "A",
     "fact": "Inventó la próspera «República de Poyais» con bonos reales, mapas falsos y billetes impresos.",
     "image_query": "Gregor MacGregor", "cover_hint": "poyais"},
    {"id": "t10", "category": "Guerra Fría y Carrera Espacial", "topic": "Chernóbil", "era": "1986 · Prípiat",
     "question": "¿En qué año ocurrió el accidente nuclear de la central de Chernóbil?",
     "options": {"A": "1979", "B": "1986", "C": "1991"}, "correct": "B",
     "fact": "Ocurrió la madrugada del 26 de abril de 1986 durante una prueba de seguridad en el reactor 4.",
     "image_query": "Chernobyl nuclear power plant", "cover_hint": "chernobil"},
    {"id": "t11", "category": "Civilizaciones Antiguas", "topic": "Biblioteca de Alejandría", "era": "Siglo III a. C. · Egipto",
     "question": "¿Cómo conseguía libros originales la Gran Biblioteca de Alejandría de los barcos que llegaban?",
     "options": {"A": "Copiaba y devolvía copias", "B": "Los compraba con especias", "C": "Solo aceptaba estatuas"}, "correct": "A",
     "fact": "Los inspectores confiscaban todo rollo a bordo, lo copiaban para el dueño y guardaban el original.",
     "image_query": "Library of Alexandria", "cover_hint": ""},
    {"id": "t12", "category": "Edad Media, Vikingos y Samuráis", "topic": "Leif Erikson en América", "era": "Año 1000 · Vinland",
     "question": "¿Qué explorador nórdico llegó a Norteamérica unos 500 años antes que Colón?",
     "options": {"A": "Ragnar Lothbrok", "B": "Leif Erikson", "C": "Harald Hardrada"}, "correct": "B",
     "fact": "Arqueólogos confirmaron asentamientos vikingos del siglo XI en L'Anse aux Meadows, Terranova.",
     "image_query": "Leif Erikson", "cover_hint": ""},
    {"id": "t13", "category": "Mujeres que Cambiaron la Historia", "topic": "Marie Curie", "era": "1903–1911 · París",
     "question": "¿Qué récord histórico único en los Premios Nobel ostenta todavía Marie Curie?",
     "options": {"A": "Dos Nobel en ciencias distintas", "B": "Tres Nobel de Literatura", "C": "Ganar a los 18 años"}, "correct": "A",
     "fact": "Ganó Física en 1903 y Química en 1911; nadie más ha ganado dos Nobel en dos ciencias diferentes.",
     "image_query": "Marie Curie", "cover_hint": ""},
    {"id": "t14", "category": "Civilizaciones Antiguas", "topic": "Quipu Inca", "era": "Siglo XV · Tahuantinsuyo",
     "question": "¿Cómo llevaban contabilidad y registros numéricos los incas sin escritura alfabética tradicional?",
     "options": {"A": "Con cuerdas de nudos (Quipus)", "B": "Monedas de bronce", "C": "Papiros del Amazonas"}, "correct": "A",
     "fact": "Los quipucamayocs codificaban censos, tributos y calendarios mediante colores, posiciones y nudos.",
     "image_query": "Quipu Inca", "cover_hint": ""},
    {"id": "t15", "category": "Inventos y Ciencia", "topic": "Ada Lovelace", "era": "1843 · Londres",
     "question": "¿Por qué es reconocida Ada Lovelace como pionera clave de la computación en el siglo XIX?",
     "options": {"A": "Escribió el primer algoritmo", "B": "Inventó el transistor", "C": "Construyó la radio FM"}, "correct": "A",
     "fact": "En 1843 publicó un algoritmo para la Máquina Analítica de Babbage y previó que procesaría música y símbolos.",
     "image_query": "Ada Lovelace", "cover_hint": ""},
    {"id": "t16", "category": "Guerra Fría y Carrera Espacial", "topic": "Valentina Tereshkova", "era": "1963 · Vostok 6",
     "question": "¿Quién fue la primera mujer en viajar al espacio en 1963 completando 48 órbitas?",
     "options": {"A": "Sally Ride", "B": "Valentina Tereshkova", "C": "Katherine Johnson"}, "correct": "B",
     "fact": "Despegó a bordo del Vostok 6 el 16 de junio de 1963 y sigue siendo la única mujer que voló en solitario.",
     "image_query": "Valentina Tereshkova", "cover_hint": ""},
    {"id": "t17", "category": "Arte, Genios y Arquitectura", "topic": "El Puente del Inca y Machu Picchu", "era": "Siglo XV · Andes",
     "question": "¿Por qué resisten sismos de gran magnitud los muros incas de Sacsayhuamán y Machu Picchu?",
     "options": {"A": "Piedras talladas sin mortero", "B": "Cables ocultos de hierro", "C": "Resina de caucho"}, "correct": "A",
     "fact": "Sus bloques poligonales encajan al milímetro y «bailan» levemente ante temblores sin colapsar.",
     "image_query": "Machu Picchu", "cover_hint": ""},
    {"id": "t18", "category": "Expediciones Extremas", "topic": "Ernest Shackleton", "era": "1914–1916 · Antártida",
     "question": "¿Qué pasó con los 28 tripulantes del barco Endurance tras quedar atrapados en el hielo antártico?",
     "options": {"A": "Todos sobrevivieron", "B": "Solo volvió el capitán", "C": "Nunca fueron hallados"}, "correct": "A",
     "fact": "Shackleton cruzó 1.300 km de océano helado en un bote salvavidas y rescató a toda su tripulación viva.",
     "image_query": "Ernest Shackleton", "cover_hint": ""},
    {"id": "t19", "category": "Mujeres que Cambiaron la Historia", "topic": "Ching Shih", "era": "1807 · Mar de China",
     "question": "¿Quién comandó una flota de más de 1.500 barcos piratas en Asia y se retiró invicta?",
     "options": {"A": "Ching Shih (Zheng Yi Sao)", "B": "Anne Bonny", "C": "Boudica"}, "correct": "A",
     "fact": "Impuso un código estricto en su confederación naval y negoció amnistía imperial en 1810.",
     "image_query": "Zheng Yi Sao", "cover_hint": ""},
    {"id": "t20", "category": "Grandes Misterios Históricos", "topic": "La República de Cospaia", "era": "1440–1826 · Italia",
     "question": "¿Por qué existió durante 386 años la diminuta «República de Cospaia» sin leyes ni ejército?",
     "options": {"A": "Un error de mapa papal", "B": "Un tratado vikingo", "C": "Una apuesta real"}, "correct": "A",
     "fact": "Al delimitar fronteras en 1440, Florencia y los Estados Pontificios confundieron dos arroyos homónimos.",
     "image_query": "Cospaia", "cover_hint": ""},
    {"id": "t21", "category": "Inventos y Ciencia", "topic": "Mecanismo de Anticitera", "era": "Siglo II a. C. · Grecia",
     "question": "¿Para qué servía el antiguo Mecanismo de Anticitera hallado en un naufragio romano?",
     "options": {"A": "Predecir eclipses y astros", "B": "Medir terremotos", "C": "Lanzar proyectiles"}, "correct": "A",
     "fact": "Contenía más de 30 engranajes de bronce considerados la primera computadora analógica astronómica conocida.",
     "image_query": "Antikythera mechanism", "cover_hint": ""},
    {"id": "t22", "category": "Edad Media, Vikingos y Samuráis", "topic": "Yasuke el samurái", "era": "1581 · Kioto",
     "question": "¿Qué distinguido guerrero africano sirvió bajo las órdenes de Oda Nobunaga en el Japón feudal?",
     "options": {"A": "Yasuke", "B": "Mansa Musa", "C": "Hannibal"}, "correct": "A",
     "fact": "Documentado en crónicas de 1581, Nobunaga le otorgó espada ceremonial, residencia y rango samurái.",
     "image_query": "Oda Nobunaga", "cover_hint": ""},
    {"id": "t23", "category": "Grandes Misterios Históricos", "topic": "El Ejército de Terracota", "era": "210 a. C. · Xi'an",
     "question": "¿Qué rasgo asombra en los más de 8.000 guerreros de terracota del emperador Qin Shi Huang?",
     "options": {"A": "Ningún rostro es idéntico", "B": "Todos son de oro puro", "C": "Flotan en mercurio"}, "correct": "A",
     "fact": "Artesanos ensamblaron cabezas, orejas y bigotes únicos para dotar de rasgos individuales a cada figura.",
     "image_query": "Terracotta Army", "cover_hint": ""},
    {"id": "t24", "category": "Expediciones Extremas", "topic": "Roald Amundsen vs Scott", "era": "1911 · Polo Sur",
     "question": "¿Qué táctica clave permitió a Roald Amundsen llegar primero al Polo Sur y regresar ileso?",
     "options": {"A": "Trineos con perros y pieles inuit", "B": "Globos aerostáticos", "C": "Pony siberiano motorizado"}, "correct": "A",
     "fact": "Aprendió técnicas árticas de supervivencia de los pueblos inuit, mientras sus rivales usaron ponis y trineos pesados.",
     "image_query": "Roald Amundsen", "cover_hint": ""},
    {"id": "t25", "category": "Guerra Fría y Carrera Espacial", "topic": "Acoustic Kitty CIA", "era": "1960s · Guerra Fría",
     "question": "¿Cuánto invirtió la CIA en los años 60 en entrenar un gato espía llamado Acoustic Kitty?",
     "options": {"A": "200 mil dólares", "B": "Unos 20 millones", "C": "50 mil dólares"}, "correct": "B",
     "fact": "Tras implantarle micrófono y antena, en su primera misión callejera fue atropellado por un taxi.",
     "image_query": "Central Intelligence Agency", "cover_hint": "gato-espia"},
]


MYTH_BANK: list[dict] = [
    {"id": "m01", "category": "Curiosidades Verificadas", "topic": "Estatura de Napoleón", "era": "Siglo XIX · Francia",
     "statement": "Napoleón Bonaparte medía menos de 1,55 metros y era muchísimo más bajo que todos sus soldados.",
     "is_true": False,
     "fact": "¡MITO! Medía cerca de 1,69 m (estatura promedio francesa entonces). El mito vino de confundir pulgadas francesas con inglesas.",
     "image_query": "Napoleon Bonaparte"},
    {"id": "m02", "category": "Edad Media, Vikingos y Samuráis", "topic": "Cascos con cuernos vikingos", "era": "Siglos VIII–XI · Escandinavia",
     "statement": "Los guerreros vikingos combatían usando pesados cascos metálicos con grandes cuernos a los lados.",
     "is_true": False,
     "fact": "¡MITO! Ningún casco vikingo auténtico de batalla tiene cuernos; los inventó el vestuario de ópera del siglo XIX.",
     "image_query": "Gjermundbu helmet"},
    {"id": "m03", "category": "Civilizaciones Antiguas", "topic": "Cleopatra y el alunizaje", "era": "69 a. C. vs 1969",
     "statement": "Cleopatra vivió más cerca en el tiempo del alunizaje del Apolo 11 que de la construcción de la Gran Pirámide de Guiza.",
     "is_true": True,
     "fact": "¡VERDAD! Guiza se construyó hacia 2560 a. C. (~2.500 años antes que Cleopatra); el Apolo 11 ocurrió ~2.000 años después.",
     "image_query": "Cleopatra"},
    {"id": "m04", "category": "Civilizaciones Antiguas", "topic": "Universidad de Oxford vs Aztecas", "era": "1096 vs 1428",
     "statement": "La Universidad de Oxford ya impartía clases antes de que se fundara el Imperio Mexica (Tenochtitlán).",
     "is_true": True,
     "fact": "¡VERDAD! En Oxford hay enseñanza documentada desde 1096, mientras México-Tenochtitlán se fundó en 1325.",
     "image_query": "University of Oxford"},
    {"id": "m05", "category": "Inventos y Ciencia", "topic": "Albert Einstein en matemáticas", "era": "1895 · Suiza",
     "statement": "Albert Einstein reprobó matemáticas en la escuela cuando era niño.",
     "is_true": False,
     "fact": "¡MITO! Desde los 15 años dominaba cálculo integral; se confundió la escala de notas suiza donde 6 era la máxima calificación.",
     "image_query": "Albert Einstein"},
    {"id": "m06", "category": "Curiosidades Verificadas", "topic": "Gran Muralla desde el espacio", "era": "China · Órbita baja",
     "statement": "La Gran Muralla China se ve claramente a simple vista desde la Luna sin telescopio.",
     "is_true": False,
     "fact": "¡MITO! Aunque mide miles de kilómetros, solo tiene unos 6 metros de ancho y ni los astronautas chinos la distinguen sin lente.",
     "image_query": "Great Wall of China"},
    {"id": "m07", "category": "Expediciones Extremas", "topic": "Colón y la Tierra plana", "era": "1492 · Europa",
     "statement": "En 1492 casi todos los sabios europeos creían que la Tierra era plana menos Cristóbal Colón.",
     "is_true": False,
     "fact": "¡MITO! Desde la antigua Grecia los sabios sabían que era esférica; el debate era el tamaño del océano hasta Asia.",
     "image_query": "Christopher Columbus"},
    {"id": "m08", "category": "Latinoamérica e Independencia", "topic": "El rango de Padilla", "era": "1823 · Gran Colombia",
     "statement": "José Prudencio Padilla recibió en vida el nombramiento oficial de Almirante por decreto formal.",
     "is_true": False,
     "fact": "¡VERDAD HISTÓRICA CURIOSSA — ES MITO! Fue ascendido a General de División, pero el título oficial de Almirante fue póstumo.",
     "image_query": "José Prudencio Padilla"},
    {"id": "m09", "category": "Arte, Genios y Arquitectura", "topic": "Mamuts y Pirámides", "era": "2500 a. C. · Siberia",
     "statement": "Todavía caminaban mamuts lanudos vivos en la Tierra mientras se levantaban las pirámides de Egipto.",
     "is_true": True,
     "fact": "¡VERDAD! Una población aislada de mamuts sobrevivió en la isla de Wrangel hasta cerca del año 1650 a. C.",
     "image_query": "Woolly mammoth"},
    {"id": "m10", "category": "Inventos y Ciencia", "topic": "Nintendo y el Imperio Otomano", "era": "1889 · Kioto",
     "statement": "La empresa Nintendo existía antes de la caída del Imperio Otomano y fabricaba cartas artesanales.",
     "is_true": True,
     "fact": "¡VERDAD! Fusajiro Yamauchi fundó Nintendo en 1889 en Kioto creando naipes hanafuda; el Imperio Otomano cayó en 1922.",
     "image_query": "Hanafuda"},
    {"id": "m11", "category": "Batallas Épicas del Mundo", "topic": "Guerra más corta de la historia", "era": "1896 · Zanzíbar",
     "statement": "La guerra registrada más corta de la historia duró menos de una hora.",
     "is_true": True,
     "fact": "¡VERDAD! La guerra anglo-zanzibariana de 1896 duró apenas entre 38 y 45 minutos.",
     "image_query": "Anglo-Zanzibar War"},
    {"id": "m12", "category": "Edad Media, Vikingos y Samuráis", "topic": "Cinturones de castidad", "era": "Siglo XIX · Museos",
     "statement": "Los cinturones de castidad medievales de hierro fueron usados masivamente por caballeros en las Cruzadas.",
     "is_true": False,
     "fact": "¡MITO! Historiadores demostraron que los ejemplares conocidos son inventos satíricos o falsificaciones del Renacimiento y siglo XIX.",
     "image_query": "Medieval knight"},
]


GUESS_BANK: list[dict] = [
    {"id": "g01", "category": "Latinoamérica e Independencia", "topic": "Simón Bolívar", "era": "1783–1830 · América",
     "answer": "Simón Bolívar", "aliases": ["bolivar", "simon bolivar", "el libertador"],
     "clues": [
         "Nació en Caracas en 1783 y juró en el Monte Sacro de Roma liberar su tierra.",
         "Fue presidente de la Gran Colombia y lideró campañas desde el Orinoco hasta los Andes.",
         "Lo conocen universalmente como «El Libertador» y murió en Santa Marta en 1830.",
     ],
     "fact": "Participó en centenares de combates y su legado político unió Venezuela, Colombia, Ecuador, Perú y Bolivia.",
     "image_query": "Simón Bolívar"},
    {"id": "g02", "category": "Inventos y Ciencia", "topic": "Nikola Tesla", "era": "1856–1943 · Nueva York",
     "answer": "Nikola Tesla", "aliases": ["tesla", "nikola tesla"],
     "clues": [
         "Nació durante una tormenta eléctrica de 1856 en el actual territorio de Croacia.",
         "Defendió la corriente alterna frente al sistema de corriente continua de Thomas Edison.",
         "Inventó la bobina que lleva su nombre y soñó con energía inalámbrica mundial.",
     ],
     "fact": "Registró cerca de 300 patentes en múltiples países y dio nombre a la unidad de densidad magnética.",
     "image_query": "Nikola Tesla"},
    {"id": "g03", "category": "Civilizaciones Antiguas", "topic": "Cleopatra VII", "era": "69–30 a. C. · Alejandría",
     "answer": "Cleopatra", "aliases": ["cleopatra", "cleopatra vii"],
     "clues": [
         "Fue la primera gobernante de su dinastía en aprender a hablar el idioma del propio pueblo egipcio.",
         "Dominaba al menos nueve idiomas y era reconocida por su erudición en astronomía y medicina.",
         "Forjó alianzas con Julio César y Marco Antonio como última reina helenística de Egipto.",
     ],
     "fact": "Descendía del general griego Ptolomeo I, compañero de Alejandro Magno.",
     "image_query": "Cleopatra"},
    {"id": "g04", "category": "Mujeres que Cambiaron la Historia", "topic": "Juana de Arco", "era": "1412–1431 · Francia",
     "answer": "Juana de Arco", "aliases": ["juana de arco", "joan of arc", "juana"],
     "clues": [
         "Creció en una aldea campesina francesa sin saber leer ni escribir en plena Guerra de los Cien Años.",
         "Con apenas 17 años levantó el asedio de Orleans vistiendo armadura completa.",
         "Murió en la hoguera a los 19 años y hoy es conocida como «La Doncella de Orleans».",
     ],
     "fact": "Su juicio fue anulado 25 años después y siglos más tarde fue declarada heroína nacional de Francia.",
     "image_query": "Joan of Arc"},
    {"id": "g05", "category": "Arte, Genios y Arquitectura", "topic": "Leonardo da Vinci", "era": "1452–1519 · Renacimiento",
     "answer": "Leonardo da Vinci", "aliases": ["da vinci", "leonardo da vinci", "leonardo"],
     "clues": [
         "Escribía gran parte de sus cuadernos al revés, en escritura especular de derecha a izquierda.",
         "Diseñó helicópteros, tanques y máquinas voladoras siglos antes de que existieran motores.",
         "Pintó «La Última Cena» y el famoso retrato de «La Gioconda» o Mona Lisa.",
     ],
     "fact": "Se conservan más de 6.000 páginas de sus códices llenas de anatomía, ingeniería y botánica.",
     "image_query": "Leonardo da Vinci"},
    {"id": "g06", "category": "Batallas Épicas del Mundo", "topic": "Julio César", "era": "100–44 a. C. · Roma",
     "answer": "Julio César", "aliases": ["julio cesar", "cesar", "julius caesar"],
     "clues": [
         "Fue capturado de joven por piratas del Mediterráneo y bromeó prometiendo volver a ejecutarlos.",
         "Cruzó el río Rubicón pronunciando la famosa frase «La suerte está echada».",
         "Reformó el calendario y cayó asesinado en el Senado de Roma en los Idus de Marzo.",
     ],
     "fact": "Su calendario juliano fijó los 365 días con año bisiesto que sirvió de base al calendario actual.",
     "image_query": "Julius Caesar"},
    {"id": "g07", "category": "Latinoamérica e Independencia", "topic": "Francisco de Miranda", "era": "1750–1816 · Caracas",
     "answer": "Francisco de Miranda", "aliases": ["miranda", "francisco de miranda"],
     "clues": [
         "Es el único americano cuyo nombre está grabado en el Arco del Triunfo de París.",
         "Combatió en la Independencia de EE. UU., la Revolución Francesa y la emancipación sudamericana.",
         "Diseñó el tricolor amarillo, azul y rojo e impulsó la primera república venezolana.",
     ],
     "fact": "Catalina la Grande de Rusia protegió su pasaporte diplomático durante su exilio europeo.",
     "image_query": "Francisco de Miranda"},
    {"id": "g08", "category": "Mujeres que Cambiaron la Historia", "topic": "Frida Kahlo", "era": "1907–1954 · Coyoacán",
     "answer": "Frida Kahlo", "aliases": ["frida kahlo", "frida"],
     "clues": [
         "Aprendió a pintar postrada en cama tras sobrevivir a un grave accidente en autobús en 1925.",
         "Su padre instaló un espejo sobre su cama para que pudiera retratarse a sí misma.",
         "Es la pintora mexicana más célebre del siglo XX, famosa por sus autorretratos de La Casa Azul.",
     ],
     "fact": "En 1939 el Museo del Louvre adquirió su cuadro «El Marco», siendo la primera obra de un artista mexicano allí.",
     "image_query": "Frida Kahlo"},
    {"id": "g09", "category": "Latinoamérica e Independencia", "topic": "Antonio José de Sucre", "era": "1795–1830 · Cumaná",
     "answer": "Antonio José de Sucre", "aliases": ["sucre", "antonio jose de sucre"],
     "clues": [
         "Nació en Cumaná y desde los 15 años ya servía como ingeniero militar patriota.",
         "Liberó Quito tras escalar de noche el volcán Pichincha en 1822.",
         "Venció en Ayacucho con 29 años y fue el primer presidente constitucional de Bolivia.",
     ],
     "fact": "Bolívar redactó su biografía llamándolo el general más capaz y digno de los ejércitos americanos.",
     "image_query": "Antonio José de Sucre"},
    {"id": "g10", "category": "Inventos y Ciencia", "topic": "Galileo Galilei", "era": "1564–1642 · Pisa",
     "answer": "Galileo Galilei", "aliases": ["galileo", "galileo galilei"],
     "clues": [
         "Perfeccionó un telescopio en 1609 y descubrió cuatro grandes lunas orbitando Júpiter.",
         "Observó cráteres en la Luna y fases en Venus que apoyaban el modelo heliocéntrico.",
         "Según la tradición, tras abjurar en 1633 murmuró «Y sin embargo se mueve».",
     ],
     "fact": "Sus descubrimientos sentaron las bases de la física experimental y la astronomía moderna.",
     "image_query": "Galileo Galilei"},
]


DUEL_BANK: list[dict] = [
    {"id": "d01", "category": "Latinoamérica e Independencia", "topic": "Duelo Bolívar vs Sucre",
     "title": "¿QUIÉN FUE MÁS DECISIVO EN LA INDEPENDENCIA?", "side_a": "Simón Bolívar", "side_b": "Antonio J. de Sucre",
     "tagline": "Comenta 1 (Bolívar) o 2 (Sucre) · Cada regalo suma x10 por diamante",
     "image_query": "Simón Bolívar", "cover_hint": "sucre"},
    {"id": "d02", "category": "Batallas Épicas del Mundo", "topic": "Duelo Padilla vs Nelson",
     "title": "¿MEJOR ESTRATEGA NAVAL DEL SIGLO XIX?", "side_a": "Alm. Padilla", "side_b": "Horatio Nelson",
     "tagline": "Comenta 1 (Padilla) o 2 (Nelson) · ¡El Caribe vs Trafalgar!",
     "image_query": "José Prudencio Padilla", "cover_hint": ""},
    {"id": "d03", "category": "Civilizaciones Antiguas", "topic": "Duelo Roma vs Esparta",
     "title": "¿EJÉRCITO MÁS TEMIBLE DE LA ANTIGÜEDAD?", "side_a": "Legiones de Roma", "side_b": "Guerreros de Esparta",
     "tagline": "Comenta 1 (Roma) o 2 (Esparta) · ¡Tú decides la batalla!",
     "image_query": "Roman legion", "cover_hint": ""},
    {"id": "d04", "category": "Batallas Épicas del Mundo", "topic": "Duelo Julio César vs Napoleón",
     "title": "¿MAYOR GENIO MILITAR DE LA HISTORIA?", "side_a": "Julio César", "side_b": "Napoleón",
     "tagline": "Comenta 1 (Julio César) o 2 (Napoleón) · Vota en vivo",
     "image_query": "Napoleon Bonaparte", "cover_hint": ""},
    {"id": "d05", "category": "Espías y Estafas Legendarias", "topic": "Duelo Garbo vs MacGregor",
     "title": "¿QUIÉN ENGAÑÓ AL MUNDO CON MÁS INGENIO?", "side_a": "Garbo (27 espías)", "side_b": "Gregor MacGregor",
     "tagline": "Comenta 1 (Garbo) o 2 (Poyais) · ¡Duelo de mentes maestras!",
     "image_query": "Juan Pujol Garcia", "cover_hint": "27-agentes"},
    {"id": "d06", "category": "Civilizaciones Antiguas", "topic": "Duelo Inca vs Mexica",
     "title": "¿CIVILIZACIÓN MÁS ASOMBROSA DE AMÉRICA?", "side_a": "Imperio Inca", "side_b": "Imperio Mexica",
     "tagline": "Comenta 1 (Inca) o 2 (Mexica) · Ingeniería vs Metrópoli",
     "image_query": "Machu Picchu", "cover_hint": ""},
    {"id": "d07", "category": "Arte, Genios y Arquitectura", "topic": "Duelo Tesla vs Da Vinci",
     "title": "¿MENTE MÁS VISIONARIA DE LA HISTORIA?", "side_a": "Nikola Tesla", "side_b": "Leonardo da Vinci",
     "tagline": "Comenta 1 (Tesla) o 2 (Da Vinci) · Genios irrepetibles",
     "image_query": "Nikola Tesla", "cover_hint": ""},
    {"id": "d08", "category": "Edad Media, Vikingos y Samuráis", "topic": "Duelo Samurái vs Vikingo",
     "title": "¿GUERRERO MÁS LETAL DE SU ÉPOCA?", "side_a": "Samurái Japonés", "side_b": "Guerrero Vikingo",
     "tagline": "Comenta 1 (Samurái) o 2 (Vikingo) · Katana vs Hacha",
     "image_query": "Samurai armor", "cover_hint": ""},
    {"id": "d09", "category": "Guerra Fría y Carrera Espacial", "topic": "Duelo Apolo 11 vs Vostok",
     "title": "¿MAYOR HITO ESPACIAL DE LA HISTORIA?", "side_a": "Llegar a la Luna", "side_b": "Primer Humano en Órbita",
     "tagline": "Comenta 1 (Luna) o 2 (Yuri Gagarin) · Carrera espacial",
     "image_query": "Apollo 11", "cover_hint": ""},
    {"id": "d10", "category": "Latinoamérica e Independencia", "topic": "Duelo Ribas vs Miranda",
     "title": "¿GESTA MÁS INSPIRADORA DE VENEZUELA?", "side_a": "Ribas en La Victoria", "side_b": "Miranda y el Tricolor",
     "tagline": "Comenta 1 (Ribas) o 2 (Miranda) · ¡Voto en vivo!",
     "image_query": "Francisco de Miranda", "cover_hint": "jose-felix-ribas"},
]


def load_used_topics(path: Optional[Path] = None) -> list[str]:
    p = path or DEFAULT_USED_TOPICS_PATH
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(x) for x in data if x][-MAX_USED_TOPICS:]
    except Exception:
        pass
    return []


def save_used_topics(topics: list[str], path: Optional[Path] = None) -> None:
    p = path or DEFAULT_USED_TOPICS_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    trimmed = topics[-MAX_USED_TOPICS:]
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(trimmed, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def preload_wikipedia_image(query: str, cache_dir: Optional[Path] = None) -> Optional[str]:
    """Busca imagen verificada de Wikipedia (ES/EN) y la cachea localmente para servir en /covers/."""
    clean = str(query or "").strip()
    if not clean:
        return None
    out_dir = cache_dir or LIVE_CACHE_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        from src.wiki_media import fetch_wikipedia_article_images

        imgs = fetch_wikipedia_article_images([clean], target_width=640)
        if not imgs:
            return None
        for cand in imgs[:3]:
            img_url = cand.get("url")
            if not img_url:
                continue
            digest = hashlib.sha1(img_url.encode("utf-8")).hexdigest()[:12]
            ext = ".png" if img_url.lower().endswith(".png") else ".jpg"
            dst = out_dir / f"round_{digest}{ext}"
            if dst.exists() and dst.stat().st_size > 1024:
                return f"/covers/{dst.name}"
            r = _HTTP_SESSION.get(img_url, timeout=6, headers={"User-Agent": "VideosEducativosLive/2.0"})
            if r.status_code == 200 and len(r.content) > 1024:
                dst.write_bytes(r.content)
                return f"/covers/{dst.name}"
    except Exception as e:
        logger.warning("Precarga de imagen Wikipedia falló para '{}': {}", clean, e)
    return None


def _validate_ai_round(mode: str, data: dict) -> Optional[dict]:
    if not isinstance(data, dict):
        return None
    topic = str(data.get("topic") or "").strip()[:70]
    era = str(data.get("era") or "Historia Universal").strip()[:48]
    image_query = str(data.get("image_query") or topic).strip()[:70]
    fact = str(data.get("fact") or "").strip()[:220]
    if not topic or not fact:
        return None

    if mode == "trivia":
        q = str(data.get("question") or "").strip()
        opts = data.get("options") or {}
        correct = str(data.get("correct") or "").strip().upper()
        if not q or not isinstance(opts, dict) or set(opts.keys()) != {"A", "B", "C"} or correct not in ("A", "B", "C"):
            return None
        return {
            "id": f"ai_{hashlib.md5(topic.encode()).hexdigest()[:6]}",
            "topic": topic,
            "era": era,
            "question": q[:160],
            "options": {k: str(opts[k]).strip()[:42] for k in ("A", "B", "C")},
            "correct": correct,
            "fact": fact,
            "image_query": image_query,
            "cover_hint": "",
        }

    if mode == "myth":
        stmt = str(data.get("statement") or "").strip()
        is_true = data.get("is_true")
        if not stmt or not isinstance(is_true, bool):
            return None
        return {
            "id": f"ai_{hashlib.md5(topic.encode()).hexdigest()[:6]}",
            "topic": topic,
            "era": era,
            "statement": stmt[:165],
            "is_true": is_true,
            "fact": fact,
            "image_query": image_query,
            "cover_hint": "",
        }

    if mode == "duel":
        title = str(data.get("title") or "").strip()
        a = str(data.get("side_a") or "").strip()[:30]
        b = str(data.get("side_b") or "").strip()[:30]
        if not title or not a or not b or a.lower() == b.lower():
            return None
        return {
            "id": f"ai_{hashlib.md5(topic.encode()).hexdigest()[:6]}",
            "topic": topic,
            "title": title[:68].upper(),
            "side_a": a,
            "side_b": b,
            "tagline": f"Comenta 1 ({a}) o 2 ({b}) · Cada regalo suma x10 por diamante",
            "image_query": image_query,
            "cover_hint": "",
        }

    if mode == "guess":
        answer = str(data.get("answer") or "").strip()[:48]
        aliases = data.get("aliases") or []
        clues = data.get("clues") or []
        if not answer or not isinstance(clues, list) or len(clues) < 3:
            return None
        clean_clues = [str(c).strip()[:120] for c in clues[:3] if str(c).strip()]
        if len(clean_clues) < 3:
            return None
        alias_list = [str(a).strip().lower() for a in ([answer] + list(aliases)) if str(a).strip()]
        return {
            "id": f"ai_{hashlib.md5(topic.encode()).hexdigest()[:6]}",
            "topic": topic,
            "era": era,
            "answer": answer,
            "aliases": list(dict.fromkeys(alias_list)),
            "clues": clean_clues,
            "fact": fact,
            "image_query": image_query,
            "cover_hint": "",
        }
    return None


def generate_ai_round(mode: str, category: str, avoid_topics: list[str]) -> Optional[dict]:
    """Genera dinámicamente una ronda histórica verificable usando Cloudflare Workers AI."""
    acc = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    tok = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if not acc or not tok or mode not in ("trivia", "myth", "duel", "guess"):
        return None

    avoid_str = ", ".join(avoid_topics[-25:]) or "ninguno"
    schemas = {
        "trivia": '{"topic":"Nombre breve","era":"Año · Lugar","question":"Pregunta histórica clara en español (<=110 chars)","options":{"A":"Opción corta","B":"Opción corta","C":"Opción corta"},"correct":"A|B|C","fact":"Dato histórico real corto","image_query":"English Wikipedia search term"}',
        "myth": '{"topic":"Nombre breve","era":"Año · Lugar","statement":"Afirmación histórica sorprendente verdadera o falsa en español (<=125 chars)","is_true":true,"fact":"Explicación corta diciendo si es Mito o Verdad","image_query":"English Wikipedia search term"}',
        "duel": '{"topic":"Nombre del duelo","title":"¿PREGUNTA ÉPICA DE DUELO?","side_a":"Bando A corto","side_b":"Bando B corto","fact":"Contexto breve","image_query":"English Wikipedia search term"}',
        "guess": '{"topic":"Nombre del personaje o hito","era":"Año · Región","answer":"Nombre exacto","aliases":["apellido","nombre corto"],"clues":["Pista 1 sutil","Pista 2 intermedia","Pista 3 muy obvia sin decir el nombre"],"fact":"Dato memorable corto","image_query":"Full Person or Landmark Name"}',
    }
    prompt = (
        f"Eres investigador documental riguroso. Categoría: «{category}».\n"
        f"Genera UNA ronda nueva y 100% verídica en español para modo '{mode}'.\n"
        f"PROHIBIDO repetir cualquiera de estos temas ya usados: {avoid_str}.\n"
        f"Responde ÚNICAMENTE con JSON válido usando exactamente esta estructura:\n{schemas[mode]}"
    )

    headers = {"Authorization": f"Bearer {tok}"}
    for model in ("@cf/meta/llama-3.3-70b-instruct-fp8-fast", "@cf/meta/llama-3.1-8b-instruct"):
        url = f"https://api.cloudflare.com/client/v4/accounts/{acc}/ai/run/{model}"
        try:
            resp = _HTTP_SESSION.post(
                url,
                headers=headers,
                json={"messages": [{"role": "user", "content": prompt}], "max_tokens": 340, "temperature": 0.75},
                timeout=10,
            )
            if resp.status_code != 200:
                continue
            raw = (resp.json().get("result") or {}).get("response", "")
            if isinstance(raw, dict):
                parsed = raw
            else:
                m = re.search(r"\{.*\}", str(raw), re.DOTALL)
                if not m:
                    continue
                parsed = json.loads(m.group(0))
            validated = _validate_ai_round(mode, parsed)
            if validated and _norm_topic(validated["topic"]) not in {_norm_topic(x) for x in avoid_topics}:
                return validated
        except Exception as e:
            logger.warning("Fallo generando ronda '{}' con {}: {}", mode, model, e)
    return None


class RoundQueueManager:
    """Administra buffer de rondas por modo, evita repeticiones y precarga imágenes."""

    _BANKS = {
        "trivia": TRIVIA_BANK,
        "myth": MYTH_BANK,
        "duel": DUEL_BANK,
        "guess": GUESS_BANK,
    }

    def __init__(self, used_path: Optional[Path] = None, cache_dir: Optional[Path] = None, allow_ai: bool = True):
        self.used_path = used_path or DEFAULT_USED_TOPICS_PATH
        self.cache_dir = cache_dir or LIVE_CACHE_DIR
        self.allow_ai = allow_ai
        self.used_topics: list[str] = load_used_topics(self.used_path)
        self._buffers: dict[str, list[dict]] = {m: [] for m in self._BANKS}
        self._shuffled_pools: dict[str, list[dict]] = {}
        self._category_idx = 0

    def _next_category(self) -> str:
        cat = CATEGORIES[self._category_idx % len(CATEGORIES)]
        self._category_idx += 1
        return cat

    def mark_used(self, topic: str) -> None:
        key = _norm_topic(topic)
        if not key:
            return
        if key not in {_norm_topic(t) for t in self.used_topics}:
            self.used_topics.append(topic.strip())
        if len(self.used_topics) > MAX_USED_TOPICS:
            self.used_topics = self.used_topics[-MAX_USED_TOPICS:]
        save_used_topics(self.used_topics, self.used_path)

    def _pick_from_bank(self, mode: str) -> dict:
        used_keys = {_norm_topic(t) for t in self.used_topics}
        pool = self._shuffled_pools.get(mode)
        if not pool:
            items = [dict(x) for x in self._BANKS[mode]]
            random.shuffle(items)
            pool = items
            self._shuffled_pools[mode] = pool

        # Priorizar temas que aún no están en used_topics
        for idx, item in enumerate(pool):
            if _norm_topic(item["topic"]) not in used_keys:
                return dict(pool.pop(idx))

        # Si ya dimos la vuelta completa a un banco pequeño, refrescar mezcla
        items = [dict(x) for x in self._BANKS[mode]]
        random.shuffle(items)
        self._shuffled_pools[mode] = items
        return dict(self._shuffled_pools[mode].pop(0))

    def refill_once(self, mode: str, resolve_cover_fn=None) -> bool:
        """Intenta pregenerar 1 ronda con IA + imagen Wikipedia y encolarla en buffer."""
        if not self.allow_ai or mode not in self._buffers or len(self._buffers[mode]) >= 2:
            return False
        cat = self._next_category()
        item = generate_ai_round(mode, cat, self.used_topics)
        if not item:
            return False
        if not item.get("preloaded_image"):
            q = item.get("image_query") or item.get("topic") or ""
            img_url = preload_wikipedia_image(q, self.cache_dir)
            if not img_url and resolve_cover_fn:
                img_url = resolve_cover_fn(item.get("cover_hint", ""), q)
            item["preloaded_image"] = img_url
        self._buffers[mode].append(item)
        return True

    def next_round(self, mode: str, resolve_cover_fn=None, fetch_image_now: bool = False) -> dict:
        if mode not in self._BANKS:
            mode = "trivia"
        buf = self._buffers[mode]
        if buf:
            chosen = buf.pop(0)
        else:
            chosen = self._pick_from_bank(mode)
            if fetch_image_now and not chosen.get("preloaded_image"):
                q = chosen.get("image_query") or chosen.get("topic") or ""
                chosen["preloaded_image"] = preload_wikipedia_image(q, self.cache_dir)

        if not chosen.get("preloaded_image") and resolve_cover_fn:
            chosen["preloaded_image"] = resolve_cover_fn(
                chosen.get("cover_hint", ""),
                chosen.get("image_query") or chosen.get("topic") or "",
            )

        self.mark_used(chosen.get("topic", ""))
        return chosen
