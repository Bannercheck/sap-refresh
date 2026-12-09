// Adım listesinin yoklaması (htmx, #steps) kullanıcı bir formla uğraşırken atlanır:
// açık bir "Atla" formu, #steps içinde bir form alanında (input, textarea, select) odak ya da
// yazılmış bir not/gerekçe varken yenileme yazılanı silerdi. Bağlantı ya da düğme odağı
// yoklamayı durdurmaz. Odak çıkınca ve form kapanınca yoklama kaldığı yerden sürer.
document.addEventListener("htmx:beforeRequest", function (event) {
  var steps = event.detail.elt;
  if (!steps || steps.id !== "steps") {
    return;
  }
  var active = document.activeElement;
  var busy = steps.querySelector("details[open]") !== null ||
    (active !== null && steps.contains(active) && active.matches("input, textarea, select"));
  var fields = steps.querySelectorAll("input[type=text], textarea");
  for (var i = 0; !busy && i < fields.length; i++) {
    busy = fields[i].value !== "";
  }
  if (busy) {
    event.preventDefault();
  }
});
