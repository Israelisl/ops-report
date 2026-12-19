"use strict";

// Formulário de envio de CSV: desliga o botão depois do envio, para o segundo
// clique não repetir o pedido. É só conforto: sem este arquivo o formulário
// funciona igual, e quem recusa o repetido é o servidor.
(function () {
  const ROTULO = "Enviar";
  const ENVIANDO = "Enviando…";

  function marcar(enviando) {
    const botao = document.getElementById("envio-botao");
    if (botao) {
      botao.disabled = enviando;
      botao.textContent = enviando ? ENVIANDO : ROTULO;
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    const formulario = document.getElementById("envio");
    if (formulario) {
      formulario.addEventListener("submit", function () {
        marcar(true);
      });
    }
  });

  // Voltar pelo histórico pode trazer a página pronta, com o botão desligado.
  window.addEventListener("pageshow", function () {
    marcar(false);
  });
})();
