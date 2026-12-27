#!/usr/bin/env python3
import unittest
from nixal_necessidades_corpo import avaliar_necessidades_corpo

class TesteNecessidadesCorpo(unittest.TestCase):
    def test_avaliar_necessidades_retorna_estrutura_valida(self):
        resultado = avaliar_necessidades_corpo()
        self.assertIn("hardware", resultado)
        self.assertIn("necessidades_ativas", resultado)
        self.assertIn("disco", resultado["hardware"])
        self.assertIn("ram", resultado["hardware"])
        self.assertIn("gpu_vram", resultado["hardware"])

if __name__ == "__main__":
    unittest.main()
