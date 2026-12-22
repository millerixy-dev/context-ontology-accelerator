permit (
  principal,
  action == SCL::Action::"viewOntology",
  resource
)
when {
  principal.resourceRoles.contains({
    "role": "ontology-viewer",
    "resourceUID": resource.namespace
  })
};
