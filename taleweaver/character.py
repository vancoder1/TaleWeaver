import json
import os
import struct
from dataclasses import asdict, dataclass
from typing import List, Optional

from PIL import Image, ImageOps

from taleweaver.config import write_json
from taleweaver.story import is_valid_name

from loguru import logger

# Big enough for a card's picture, small enough to stay quick in the browser
PICTURE_SIZE = (512, 768)
# What a broken picture can raise, a huge one is refused before it's read
PICTURE_ERRORS = (OSError, ValueError, Image.DecompressionBombError)


@dataclass
class Character:
    name: str
    backstory: str

    def save(self, characters_dir: str) -> None:
        os.makedirs(characters_dir, exist_ok=True)
        write_json(_character_path(characters_dir, self.name), asdict(self))

    @classmethod
    def load(cls, characters_dir: str, name: str) -> 'Character':
        with open(_character_path(characters_dir, name), 'r', encoding='utf-8-sig') as f:
            character = cls(**json.load(f))
        # A copy made by hand still has the old name inside
        character.name = name
        return character


def list_characters(characters_dir: str) -> List[str]:
    if not os.path.isdir(characters_dir):
        return []
    return sorted((file[:-5] for file in os.listdir(characters_dir) if file.endswith('.json')), key=str.lower)


def character_exists(characters_dir: str, name: str) -> bool:
    return is_valid_name(name) and os.path.exists(_character_path(characters_dir, name))


def picture_path(characters_dir: str, name: str) -> Optional[str]:
    path = os.path.join(characters_dir, f"{name}.png")
    return path if os.path.exists(path) else None


def save_picture(characters_dir: str, name: str, image_path: str) -> None:
    with Image.open(image_path) as image:
        # Pillow only warns up to twice its limit, but that's still hundreds of MB
        if image.width * image.height > Image.MAX_IMAGE_PIXELS:
            raise ValueError('The picture is too big')
        try:
            # A phone only notes which way is up, and that note doesn't make it into the PNG
            image = ImageOps.exif_transpose(image)
        except (struct.error, SyntaxError, ValueError, TypeError) as e:
            logger.error(f"Failed to read which way is up in the picture of {name}: {e}")
        # A CMYK photo can't be saved as PNG as it is
        image = image.convert('RGBA')
        image.thumbnail(PICTURE_SIZE)
        image.save(os.path.join(characters_dir, f"{name}.png"), 'PNG')


def remove_picture(characters_dir: str, name: str) -> None:
    picture = picture_path(characters_dir, name)
    if picture:
        os.remove(picture)


def delete_character(characters_dir: str, name: str) -> None:
    os.remove(_character_path(characters_dir, name))
    remove_picture(characters_dir, name)


def _character_path(characters_dir: str, name: str) -> str:
    return os.path.join(characters_dir, f"{name}.json")
