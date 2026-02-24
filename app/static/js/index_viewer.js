const postSortForm = document.querySelector(".comment-sort-form");
const postSortSelect = document.getElementById("post-sort");

if (postSortForm && postSortSelect) {
  postSortSelect.addEventListener("change", () => {
    postSortForm.submit();
  });
}
